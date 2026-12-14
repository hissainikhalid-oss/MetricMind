import re
from typing import Dict, Any, Optional, List

from sqlalchemy import text

MAX_GROUP_RESULTS = 20

try:
    from .database import get_engine
    from .semantic_engine import SemanticEngine
except ImportError:
    from database import get_engine
    from semantic_engine import SemanticEngine


class QueryEngine:

    def __init__(self):
        self.semantic = SemanticEngine()
        self.engine = get_engine()

        self.region_aliases = {
            "europe": "Europe",
            "european": "Europe",
            "north america": "North America",
            "north american": "North America",
            "asia pacific": "Asia Pacific",
            "apac": "Asia Pacific",
            "asian pacific": "Asia Pacific",
            "middle east": "Middle East",
            "middle eastern": "Middle East",
        }

    # -----------------------------------------------------
    # Detect filters from natural language
    # -----------------------------------------------------

    def detect_filters(self, question: str) -> Dict[str, Any]:
        question_lower = question.lower()
        filters = {}

        for phrase, region in self.region_aliases.items():
            if phrase in question_lower:
                filters["region"] = region
                break

        year_match = re.search(r"\b(20\d{2})\b", question_lower)
        if year_match:
            filters["year"] = int(year_match.group(1))

        quarter_match = re.search(r"\bq([1-4])\b", question_lower)
        if quarter_match:
            filters["quarter"] = f"Q{quarter_match.group(1)}"

        return filters

    # -----------------------------------------------------
    # Detect grouping from natural-language intent
    # -----------------------------------------------------

    def detect_group_by(self, question: str) -> Optional[str]:
        q = re.sub(r"\s+", " ", question.lower()).strip()

        patterns = {
            "region": [
                r"\bby regions?\b",
                r"\bacross (?:all )?regions?\b",
                r"\bwhich region\b",
                r"\bregional revenue\b",
                r"\bregion(?:s)? (?:generates?|has|with)\b",
            ],
            "product": [
                r"\bby products?\b",
                r"\btop\s+(?:\d+|\w+)\s+products?\b",
                r"\bproducts? (?:by|ranked|with|generating)\b",
                r"\bwhich products?\b",
                r"\bbest[- ]selling products?\b",
            ],
            "country": [
                r"\bby countries\b",
                r"\bby country\b",
                r"\bacross (?:all )?countries\b",
                r"\bwhich country\b",
            ],
            "category": [
                r"\bby categories\b",
                r"\bby category\b",
                r"\bacross (?:all )?categories\b",
                r"\bwhich categor(?:y|ies)\b",
                r"\btop\s+(?:\d+|\w+)\s+categories\b",
            ],
            "quarter": [
                r"\bby quarters?\b",
                r"\bacross (?:all )?quarters?\b",
                r"\bquarterly\b",
            ],
            "year": [
                r"\bby years?\b",
                r"\bacross (?:all )?years?\b",
                r"\byearly\b",
            ],
            "month": [
                r"\bby months?\b",
                r"\bacross (?:all )?months?\b",
                r"\bmonthly\b",
            ],
        }

        for dimension, expressions in patterns.items():
            if any(re.search(pattern, q) for pattern in expressions):
                return dimension

        return None

    # -----------------------------------------------------
    # Detect requested number of ranked results
    # -----------------------------------------------------

    def detect_limit(self, question: str, group_by: Optional[str]) -> int:
        if not group_by:
            return MAX_GROUP_RESULTS

        match = re.search(r"\btop\s+(\d+)\b", question.lower())
        if match:
            return max(1, min(int(match.group(1)), MAX_GROUP_RESULTS))

        # "Which region has the highest..." asks for the single leader.
        if re.search(r"\b(which|what)\b.*\b(highest|most|largest|best)\b", question.lower()):
            return 1

        return MAX_GROUP_RESULTS

    # -----------------------------------------------------
    # Build governed query
    # -----------------------------------------------------

    def build_query(
        self,
        metric_name: str,
        filters: Optional[Dict[str, Any]] = None,
        group_by: Optional[str] = None,
        limit: int = MAX_GROUP_RESULTS,
    ):
        metric_expression = self.semantic.get_metric_expression(metric_name)
        table_name = self.semantic.get_table_name()
        params = {}

        if group_by:
            dimension = self.semantic.get_dimension(group_by)
            dimension_column = dimension["column"]
            select_clause = f"{dimension_column} AS dimension, {metric_expression} AS value"
        else:
            select_clause = f"{metric_expression} AS value"

        sql = f"""
        SELECT
            {select_clause}
        FROM {table_name}
        """

        where_conditions = []
        if filters:
            for filter_name, filter_value in filters.items():
                dimension = self.semantic.get_dimension(filter_name)
                column = dimension["column"]
                parameter_name = f"filter_{filter_name}"
                where_conditions.append(f"{column} = :{parameter_name}")
                params[parameter_name] = filter_value

        if where_conditions:
            sql += "\nWHERE " + " AND ".join(where_conditions)

        if group_by:
            sql += f"\nGROUP BY {dimension_column}"
            sql += "\nORDER BY value DESC"
            safe_limit = max(1, min(int(limit), MAX_GROUP_RESULTS))
            sql += f"\nLIMIT {safe_limit}"

        return text(sql), params

    # -----------------------------------------------------
    # Execute query
    # -----------------------------------------------------

    def execute_query(
        self,
        metric_name: str,
        filters: Optional[Dict[str, Any]] = None,
        group_by: Optional[str] = None,
        limit: int = MAX_GROUP_RESULTS,
    ) -> List[Dict[str, Any]]:
        query, params = self.build_query(
            metric_name=metric_name,
            filters=filters,
            group_by=group_by,
            limit=limit,
        )

        with self.engine.connect() as connection:
            result = connection.execute(query, params)
            rows = result.fetchall()

        output = []
        for row in rows:
            if group_by:
                output.append({"dimension": row.dimension, "value": row.value})
            else:
                output.append({"value": row.value})

        return output

    # -----------------------------------------------------
    # Format values
    # -----------------------------------------------------

    def format_value(self, metric_name: str, value) -> str:
        metric = self.semantic.get_metric(metric_name)
        metric_format = metric.get("format", "number")

        if value is None:
            return "No data"
        if metric_format == "currency":
            return f"${value:,.2f}"
        if metric_format == "percentage":
            return f"{value:.2f}%"
        if metric_format == "integer":
            return f"{int(value):,}"
        return f"{value:,.2f}"

    # -----------------------------------------------------
    # Build conversational answer
    # -----------------------------------------------------

    def build_answer(
        self,
        metric_name: str,
        filters: Dict[str, Any],
        group_by: Optional[str],
        results: List[Dict[str, Any]],
        question: str = "",
        limit: int = MAX_GROUP_RESULTS,
    ) -> str:
        metric = self.semantic.get_metric(metric_name)
        label = metric["label"]

        if group_by:
            if not results:
                return f"No data was found for {label}."

            if limit == 1 or len(results) == 1:
                top_result = results[0]
                return (
                    f"{top_result['dimension']} has the highest {label.lower()} "
                    f"at {self.format_value(metric_name, top_result['value'])}."
                )

            if re.search(r"\btop\s+\d+\b", question.lower()):
                heading = f"Top {len(results)} {group_by}s by {label.lower()}"
            else:
                heading = f"{label} by {group_by}"

            ranked = [
                f"{index}. {item['dimension']}: {self.format_value(metric_name, item['value'])}"
                for index, item in enumerate(results, start=1)
            ]
            return heading + ": " + "; ".join(ranked) + "."

        if not results:
            return f"No data was found for {label}."

        value = self.format_value(metric_name, results[0]["value"])
        context_parts = []

        if "region" in filters:
            context_parts.append(filters["region"])
        if "quarter" in filters:
            context_parts.append(filters["quarter"])
        if "year" in filters:
            context_parts.append(str(filters["year"]))

        if context_parts:
            context = " ".join(str(item) for item in context_parts)
            return f"{label} for {context} was {value}."

        return f"{label} was {value}."

    # -----------------------------------------------------
    # Natural-language query interface
    # -----------------------------------------------------

    def ask(self, question: str) -> Dict[str, Any]:
        metric_name = self.semantic.find_metric(question)

        if not metric_name:
            return {
                "success": False,
                "question": question,
                "error": "No governed metric could be identified.",
            }

        filters = self.detect_filters(question)
        group_by = self.detect_group_by(question)
        limit = self.detect_limit(question, group_by)

        query, params = self.build_query(
            metric_name=metric_name,
            filters=filters,
            group_by=group_by,
            limit=limit,
        )

        results = self.execute_query(
            metric_name=metric_name,
            filters=filters,
            group_by=group_by,
            limit=limit,
        )

        formatted_results = []
        for item in results:
            formatted_item = dict(item)
            formatted_item["formatted_value"] = self.format_value(
                metric_name, item["value"]
            )
            formatted_results.append(formatted_item)

        governance = self.semantic.metric_governance_info(metric_name)
        answer = self.build_answer(
            metric_name=metric_name,
            filters=filters,
            group_by=group_by,
            results=results,
            question=question,
            limit=limit,
        )

        return {
            "success": True,
            "question": question,
            "answer": answer,
            "metric": metric_name,
            "metric_label": governance["label"],
            "metric_definition": governance["definition"],
            "governed": True,
            "query_governance": {
                "approved_metric": True,
                "approved_dimensions": True,
                "parameterized_filters": True,
                "max_group_results": MAX_GROUP_RESULTS,
            },
            "filters": filters,
            "group_by": group_by,
            "query": str(query),
            "parameters": params,
            "results": formatted_results,
        }


# ---------------------------------------------------------
# Testing
# ---------------------------------------------------------

if __name__ == "__main__":
    query_engine = QueryEngine()

    questions = [
        "What is our total revenue?",
        "Which region generates the highest revenue?",
        "What are the top 5 products by revenue?",
        "Compare revenue across all regions.",
        "Show revenue by region",
    ]

    print("=" * 70)
    print("METRICMIND GOVERNED QUERY ENGINE")
    print("=" * 70)

    for question in questions:
        print("\n" + "-" * 70)
        print(f"QUESTION: {question}")

        response = query_engine.ask(question)

        if not response["success"]:
            print(f"ERROR: {response['error']}")
            continue

        print(f"METRIC: {response['metric']}")
        print(f"FILTERS: {response['filters']}")
        print(f"GROUP BY: {response['group_by']}")
        print(f"ANSWER: {response['answer']}")
        print("RESULTS:")

        for result in response["results"]:
            if response["group_by"]:
                print(f"  {result['dimension']}: {result['formatted_value']}")
            else:
                print(f"  {result['formatted_value']}")
