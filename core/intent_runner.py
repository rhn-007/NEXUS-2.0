"""
NEXUS Intent Runner

Decides how a message is carried out, in this order:
  1. a clear multi-step request (fast path),
  2. the existing tool router, exactly as before,
  3. a clear single request in other words (fast path),
  4. the fixed model planner for known action schemas,
  5. the bounded registry-driven agent when the fixed planner cannot map a request.
Anything left over is normal conversation. A single tool or a single lookup
runs directly; the agent is for work whose steps need coordinating.
"""

import re
import time

from core.capabilities import answer as capability_answer
from core.exchanges import facts_from
from core.followups import MEDIA_HELP, MEETING_HELP, FollowUps
from core.intent import BUILTIN_ACTIONS, Step
from core.requirements import (
    depends_on_result,
    has_subject,
    is_general_question,
    is_question,
    needs_research,
    relevant_history,
    required_capabilities,
)
from tools.meet import looks_like_code_attempt, parse_meet_code
from tools.router import ToolResult
from tools.system_info import describe_explanation, describe_summary
from utils.logger import setup_logger


logger = setup_logger(__name__)


class IntentRunner:

    def __init__(
        self,
        router,
        fast,
        planner,
        run_builtin,
        observer=None,
        history=None,
        task_manager=None,
        agent_loop=None
    ):

        self.router = router
        self.fast = fast
        self.planner = planner
        self.run_builtin = run_builtin
        self.observer = observer
        self.history = history
        self.task_manager = task_manager
        self.agent_loop = agent_loop

        # Set after NEXUS asks for a meeting code, so the next message
        # is read as the code.
        self.pending = None

        # What the last answer was about, so "anything else?" has meaning.
        self.followups = FollowUps()

    # ======================================================
    # RESOLVE
    # ======================================================

    def resolve(self, text, recent=None):
        """Return a ToolResult. success=False means: just chat."""

        started = time.perf_counter()
        path = "none"
        actions = []
        decision = None
        planner_ms = None

        try:

            if self.pending:

                answered = self._answer_pending(text)

                if answered is not None:

                    path = "pending"

                    return answered

            normalized_request = " ".join(
                str(text or "").lower().strip(" .!?").split()
            )
            if self.agent_loop and normalized_request in {
                "resume latest task",
                "resume my latest task",
                "resume last task",
            }:
                path = "agent_resume"
                return self.agent_loop.resume_latest()

            if self.task_manager:
                try:
                    task_answer = self.task_manager.answer(text)
                except Exception as error:
                    logger.warning("Could not read task history: %s", error)
                    task_answer = None
                if task_answer:
                    path = "tasks"
                    return ToolResult(True, task_answer)

            about_me = capability_answer(text)

            if about_me:

                path = "capabilities"

                return ToolResult(True, about_me)

            if self.history:

                past = self.history.answer(text)

                if past:

                    path = "history"

                    return ToolResult(True, past)

            follow = self._follow_up(text)

            if follow is not None:

                path = "followup"

                return follow

            steps = self.fast.fast_steps(text)
            # Signals and step names only: never the request itself.
            logger.info(
                "Routing: capabilities=%s fast_actions=%s",
                sorted(required_capabilities(text)), [s.action for s in steps]
            )

            # Work whose later parts need earlier results cannot be split into
            # independent fixed steps.
            if self.agent_loop and self._needs_agent(text, steps):
                agent_result = self._run_agent(text, recent)
                if agent_result is not None:
                    path = "agent"
                    return agent_result

            if len(steps) > 1:

                path = "fast_multi"
                actions = [step.action for step in steps]

                return self._run_steps(steps, text)

            if steps and steps[0].first:

                # The router would read this sentence differently.
                path = "fast"
                actions = [step.action for step in steps]

                return self._run_steps(steps, text)

            # Fresh external facts belong in the registry-driven agent so
            # research observations can be followed by calculations or other
            # requested tools before the agent finalizes the task.
            # A plain "research X" command needs no planning model: the
            # router runs it directly, as before.
            plain_research = (
                [step.action for step in steps] == ["research"]
                and "calculation" not in required_capabilities(text)
                and not depends_on_result(text)
            )
            if not plain_research and self._is_live_research_request(text):
                if self.agent_loop and not self._is_single_lookup(text, steps):
                    agent_result = self._run_agent(text, recent)
                    if agent_result is not None:
                        path = "agent_research"
                        return agent_result
                # Never let a live question fall through to model memory.
                path = "research"
                result = self.router.execute_named(
                    self._research_tools()[0].name, {"query": text}, match_query=text
                )
                self._add_sources(result)
                if result.success and "calculation" in required_capabilities(text):
                    # Never let the requested sum disappear silently.
                    result.message += (
                        "\n\nI did not run the calculation: I couldn't reliably tie "
                        "it to a figure. Tell me which number to use."
                    )
                self._remember(text, "research", text, result)
                self.followups.clear()
                return result

            result = self.router.execute(text)

            if result.success or getattr(result, "handled", False) is True:

                path = "router"

                self._remember(text, "command", text, result)

                self.followups.note_text(text)

                return result

            if steps:

                path = "fast"
                actions = [step.action for step in steps]

                return self._run_steps(steps, text)

            if self.fast.looks_like_request(text) and not (
                is_general_question(text) and not required_capabilities(text)
            ):

                plan = self.planner.plan(text, relevant_history(text, recent))

                path = "planner"
                decision = plan.kind if plan.valid else "invalid"
                planner_ms = plan.planner_ms

                if plan.kind == "ask":

                    if plan.expects:
                        self.pending = {"kind": plan.expects, "tries": 0}

                    return ToolResult(True, plan.question)

                if plan.kind == "act":

                    actions = [step.action for step in plan.steps]

                    return self._run_steps(plan.steps, text)

                # The fixed planner remains the preferred route for known
                # NEXUS actions. The registry-driven agent is the bounded
                # fallback for requests that planner cannot map confidently.
                # A question the planner read as conversation gets one
                # normal reply, not a second planning pass.
                chat = (plan.valid and plan.kind == "chat" and is_question(text)
                        and not required_capabilities(text))
                if self.agent_loop and not chat:
                    agent_result = self._run_agent(text, recent)
                    if agent_result is not None:
                        path = "agent"
                        return agent_result

            # Plain conversation: the last feature is no longer the topic.
            self.followups.clear()

            return result

        except Exception as error:

            logger.exception("Intent resolution error: %s", error)

            # A lookup, sum or PC reading must not turn into a model guess.
            if required_capabilities(text):
                return ToolResult(
                    False,
                    "Something went wrong while handling that, so I don't have a "
                    "result for it. Please try again.",
                    handled=True
                )

            return ToolResult()

        finally:

            logger.info("Routing: path=%s", path if path != "none" else "chat")

            if path not in ("none", "router") or decision:

                self._record(path, actions, decision, planner_ms, started)

    def _run_agent(self, text, recent):
        """The agent's result, or None when it did not take the request."""
        result = self.agent_loop.run(text, recent)
        logger.info("Routing: agent %s",
                    "declined" if result is None else "handled the request")
        if result is not None and (
            result.success or getattr(result, "handled", False) is True
        ):
            return result
        return None

    def _research_tools(self):
        registry = getattr(self.router, "registry", None)
        if registry is None:
            return []
        try:
            return list(registry.find_by_capability("web_research"))
        except Exception:
            return []

    @staticmethod
    def _add_sources(result):
        """A research answer always shows where it came from."""
        missing = [
            source for source in result.data.get("sources", [])
            if isinstance(source, dict) and source.get("url")
            and source["url"] not in result.message
        ]
        if result.success and missing:
            result.message += "\n\nSources, not independently verified:\n" + "\n".join(
                f"- {source.get('title') or source['url']}: {source['url']}"
                for source in missing)

    def _is_single_lookup(self, text, steps):
        """One thing to look up and nothing to coordinate with it."""
        # "... and when was it released" is a detail of the same lookup,
        # not a later step that needs its result.
        main = re.sub(r"\band when (?:was|is) (?:it|that) released\b", "",
                      str(text or ""), flags=re.IGNORECASE)
        return (
            required_capabilities(text) == {"web_research"}
            and len(steps) < 2
            and has_subject(text)
            and not depends_on_result(main)
            # Several subjects need several lookups.
            and not re.search(r"\b(?:two|three|both|each|several)\b",
                              str(text).casefold())
            # "and ..." must only add detail about the same lookup.
            and not re.search(
                r"\b(?:and|then)\b(?!\s+(?:(?:please|also)\s+)?(?:(?:(?:provide|"
                r"give|include|cite|show|list|tell)(?: me)?\s+)?(?:the |your |its )?"
                r"(?:sources?|references?|release|date)|when\b|find the release))",
                main.casefold())
        )

    def _is_live_research_request(self, text):
        """Freshness-oriented requests, when a web research tool exists."""
        return needs_research(text) and bool(self._research_tools())

    def _needs_agent(self, text, steps):
        needed = required_capabilities(text)
        if "web_research" in needed and self._research_tools():
            return depends_on_result(text) or (
                "calculation" in needed
                and "calculate" not in [step.action for step in steps]
            )
        # Several kinds of work that the fixed steps do not all cover, whether
        # or not one depends on another.
        covers = {"calculate": "calculation", "system_info": "system_read"}
        covered = {covers.get(step.action) for step in steps}
        return len(needed) > 1 and (
            bool(needed - covered) or (len(steps) < 2 and depends_on_result(text))
        )

    # ======================================================
    # FOLLOW-UP: THE MEETING CODE
    # ======================================================

    CANCEL_WORDS = ("cancel", "never mind", "nevermind", "forget it", "stop")

    def _answer_pending(self, text):
        """
        NEXUS just asked for a meeting code. Return a ToolResult if this
        message answers it, or None to treat it as an ordinary request.
        """

        state = self.pending

        lowered = str(text or "").lower().strip(" .!?")

        if lowered in self.CANCEL_WORDS:

            self.pending = None

            return ToolResult(True, "Okay, cancelled.")

        code = parse_meet_code(text)

        if code:

            self.pending = None

            return self._run_steps(
                [Step("join_meeting", code, f"join meeting {code}")],
                text
            )

        state["tries"] += 1

        if (
            state["tries"] <= 2
            and not self.fast.fast_steps(text)
            and looks_like_code_attempt(text)
        ):

            return ToolResult(
                True,
                "I didn't catch the code clearly. Say it again, or spell "
                "it with words like alpha, bravo, charlie."
            )

        self.pending = None

        return None

    # ======================================================
    # RUN STEPS
    # ======================================================

    def _run_steps(self, steps, request=""):

        messages = []
        spoken_parts = []
        facts = []
        task_id = None
        task_failed = False

        # Keep the current fast path and planner. Only multi-step requests
        # need a durable task record; one-step commands remain lightweight.
        has_missing_meeting_code = any(
            step.action == "join_meeting" and not step.value
            for step in steps
        )
        if self.task_manager and len(steps) > 1 and not has_missing_meeting_code:
            try:
                task_id = self.task_manager.create_task(request, steps)
            except Exception as error:
                logger.warning("Could not create task history: %s", error)

        for position, step in enumerate(steps):

            if step.action == "join_meeting" and not step.value:

                self.pending = {"kind": "meet_code", "tries": 0}
                messages.append("What's the meeting code?")
                spoken_parts.append(messages[-1])

                break

            if task_id:
                self._task_call("start_step", task_id, position)

            try:
                if step.action not in BUILTIN_ACTIONS:

                    result = self.router.execute(step.command)
                    message = result.message or ""

                    self._remember(request, step.action, step.command, result)

                    if not result.success:

                        # Failure must be reflected in the returned result even
                        # when persistent task tracking is unavailable or this
                        # is a single-step command.
                        task_failed = True

                        if task_id:
                            self._task_call(
                                "finish_step", task_id, position, "failed", message
                            )
                            self._task_call("skip_remaining", task_id, position)
                            self._task_call(
                                "set_task_status", task_id, "failed",
                                message or "A task step failed."
                            )

                        messages.append(
                            message
                            or f"I couldn't do that ({step.action.replace('_', ' ')})."
                        )
                        spoken_parts.append(messages[-1])

                        break

                    spoken = getattr(result, "spoken", None)
                    facts += facts_from(getattr(result, "data", None))
                    self.followups.note_step(step)

                else:

                    message = self.run_builtin(step.action, step.value)
                    spoken = None

                if task_id:
                    self._task_call(
                        "finish_step", task_id, position, "completed",
                        message or "Completed."
                    )

                if message:
                    messages.append(message)
                    spoken_parts.append(spoken or message)

            except Exception as error:
                task_failed = True
                logger.exception("Task step %s failed: %s", position, error)

                if task_id:
                    self._task_call(
                        "finish_step", task_id, position, "failed", str(error)
                    )
                    self._task_call("skip_remaining", task_id, position)
                    self._task_call("set_task_status", task_id, "failed", str(error))

                failure_message = (
                    f"I couldn't complete the {step.action.replace('_', ' ')} step: "
                    f"{error}"
                )
                messages.append(failure_message)
                spoken_parts.append(failure_message)
                break

        shown = "\n".join(messages) or "Done."
        said = "\n".join(spoken_parts) or "Done."

        if task_id and not task_failed:
            try:
                self._task_call("complete_task", task_id, shown)
            except Exception as error:
                logger.warning("Could not complete task history: %s", error)

        return ToolResult(
            not task_failed,
            shown,
            said if said != shown else None,
            handled=True,
            data={"facts": facts} if facts else None
        )

    # ======================================================
    # FOLLOW-UPS ON A FEATURE
    # ======================================================

    def _follow_up(self, text):
        """Answer a short follow-up to the last feature, or return None."""

        match = self.followups.match(text)

        if not match:
            return None

        kind, value = match
        state = self.followups.state

        if kind == "topic":
            return self._run_command(text, f"system info {value}")

        if kind == "else":
            return self._anything_else(text, state)

        if kind == "explain":
            return self._explain(state)

        if kind == "media":
            return self._run_command(text, f"media {value}")

        if kind == "again":
            return self._run_command(text, state.get("command") or "")

        if kind == "meeting":

            return self._run_steps(
                [Step("start_meeting", "", "start meeting", first=True)],
                text
            )

        return None

    def _run_command(self, text, command):

        if not command:
            return None

        result = self.router.execute(command)

        self._remember(text, "followup", command, result)

        if result.success:
            self.followups.note_text(command)

        return result if result.message else None

    def _system_reading(self):
        """(cpu, memory, battery, disks) from the PC, or None."""

        try:

            tool = self.router.registry.get("system")
            reader = tool.reader

            return (
                reader.cpu_percent(), reader.memory(),
                reader.battery(), reader.disks()
            )

        except Exception as error:

            logger.warning("Could not read the PC for a follow-up: %s", error)

            return None

    def _anything_else(self, text, state):

        feature = state["feature"]

        if feature == "media":
            return ToolResult(True, MEDIA_HELP)

        if feature == "meeting":
            return ToolResult(True, MEETING_HELP)

        topic = self.followups.next_pc_topic()

        if topic:
            return self._run_command(text, f"system info {topic}")

        message = "That's everything I can see on your PC."

        reading = self._system_reading()

        if reading:

            summary = describe_summary(*reading)

            if summary.startswith(("Heads up", "Mostly fine")):
                message += " " + summary

        return ToolResult(True, message)

    def _explain(self, state):

        reading = self._system_reading()

        if not reading:
            return None

        return ToolResult(
            True, describe_explanation(state["topic"], *reading)
        )

    def _task_call(self, method, *args):
        """Task-history failures must never prevent the underlying action."""
        if not self.task_manager:
            return None
        try:
            return getattr(self.task_manager, method)(*args)
        except Exception as error:
            logger.warning("Task history operation %s failed: %s", method, error)
            return None

    # ======================================================
    # ACTION HISTORY
    # ======================================================

    def _remember(self, request, action, command, result):

        if not self.history:
            return

        self.history.record(
            request,
            action,
            command,
            result.success,
            result.message
        )

    # ======================================================
    # OBSERVATION
    # ======================================================

    def _record(self, path, actions, decision, planner_ms, started):

        if not self.observer:
            return

        metadata = {"path": path, "actions": actions}

        if decision:
            metadata["decision"] = decision

        if planner_ms is not None:
            metadata["planner_ms"] = planner_ms

        try:

            self.observer.record_event(
                event_type="intent_resolution",
                status="completed",
                duration_ms=(time.perf_counter() - started) * 1000,
                metadata=metadata
            )

        except Exception as error:

            logger.warning("Could not record intent metrics: %s", error)
