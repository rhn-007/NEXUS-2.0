"""
NEXUS Calculator Tool

Handles basic mathematical expressions.
"""

import re
import ast
import operator


class AgentCalculatorTool:
    """Read-only arithmetic tool exposed to the registry-driven agent."""

    name = "agent_calculator"
    description = (
        "Performs safe arithmetic and common calculations expressed in natural "
        "language, including ratios, percentages, and basic numeric expressions."
    )
    category = "calculation"
    capabilities = ("calculation",)

    def can_handle(self, query):
        text = str(query or "").lower()
        has_numbers = len(re.findall(r"\d+(?:\.\d+)?", text)) >= 2
        return has_numbers and (
            any(word in text for word in (
                "calculate", "calculation", "percentage", "percent",
                "work out", "compute", "how much"
            ))
            or re.search(r"\d+(?:\.\d+)?\s*(?:gb|mb|%)?\s+out of\s+\d", text)
        )

    def execute(self, query):
        text = str(query or "").lower()
        match = re.search(
            r"(\d+(?:\.\d+)?)\s*(?:gb|mb)?\s+out of\s+(\d+(?:\.\d+)?)",
            text
        )
        if match and any(word in text for word in ("percentage", "percent", "%")):
            numerator, denominator = map(float, match.groups())
            if denominator == 0:
                return "Cannot calculate a percentage with a zero denominator."
            value = numerator / denominator * 100
            rendered = f"{value:.10g}%"
            return (
                f"({numerator:g} / {denominator:g}) × 100 = {rendered}"
            )

        expression = re.search(
            r"(?:calculate|compute|work out|what is|solve)\s+([0-9().+*/% -]+)",
            text
        )
        if not expression:
            return "I couldn't extract a safe arithmetic expression."
        try:
            value = CalculatorTool().safe_eval(expression.group(1).strip())
        except Exception:
            return "I couldn't safely evaluate that arithmetic expression."
        return str(value)


class CalculatorTool:


    name = "calculator"



    def can_handle(
        self,
        text
    ):

        if not text:

            return False


        text = text.lower()


        keywords = [

            "calculate",

            "what is",

            "solve",

        ]


        math_symbols = [

            "+",

            "-",

            "*",

            "/",

            "%"

        ]


        return (

            any(
                word in text
                for word in keywords
            )

            and

            any(
                symbol in text
                for symbol in math_symbols
            )

        )



    def execute(
        self,
        text
    ):


        try:


            expression = self.extract_expression(
                text
            )


            if not expression:

                return None



            result = self.safe_eval(
                expression
            )


            return str(result)



        except Exception:


            return None




    def extract_expression(
        self,
        text
    ):


        text = text.lower()


        text = text.replace(

            "what is",

            ""

        )


        text = text.replace(

            "calculate",

            ""

        )


        text = text.replace(

            "solve",

            ""

        )


        return text.strip()




    def safe_eval(
        self,
        expression
    ):


        allowed = {

            ast.Add: operator.add,

            ast.Sub: operator.sub,

            ast.Mult: operator.mul,

            ast.Div: operator.truediv,

            ast.Mod: operator.mod

        }



        def evaluate(node):


            if isinstance(
                node,
                ast.Constant
            ):

                return node.value



            if isinstance(
                node,
                ast.BinOp
            ):

                operation = allowed[
                    type(node.op)
                ]


                return operation(

                    evaluate(node.left),

                    evaluate(node.right)

                )


            raise ValueError(
                "Invalid expression"
            )



        tree = ast.parse(

            expression,

            mode="eval"

        )


        return evaluate(
            tree.body
        )
