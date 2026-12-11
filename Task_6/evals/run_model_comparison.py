"""Compare two configured models using the same client and labelled cases."""

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

TASK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK_ROOT))
load_dotenv(TASK_ROOT / ".env")

from src.llm.client import LLMError, clear_result_cache, triage_with_llm
from src.llm.schema import TriageRefusal, TriageResult

CASES_PATH = Path(__file__).with_name("cases.json")


def evaluate_model(model: str, cases: list[dict[str, object]]) -> tuple[int, bool]:
    """Run each case against one model and print its score and mismatches."""
    os.environ["LLM_MODEL"] = model
    os.environ["LLM_STUB"] = "0"
    os.environ["LLM_ENABLED"] = "true"
    category_matches = 0
    team_matches = 0
    fully_matched = 0
    provider_failed = False

    for index, case in enumerate(cases, start=1):
        clear_result_cache()
        result: TriageResult | TriageRefusal | None = None
        try:
            result = triage_with_llm(str(case["text"]))
            answer = result.model_dump(mode="json")
        except LLMError as error:
            answer = {}
            provider_failed = True
            print(f"- Case {index}: provider error: {error}")

        if isinstance(result, TriageRefusal):
            print(f"- Case {index}: model refused the request.")

        category_matches_case = answer.get("category") == case["expected_category"]
        team_matches_case = answer.get("suggested_team") == case["expected_team"]
        if category_matches_case:
            category_matches += 1
        if team_matches_case:
            team_matches += 1

        issues = []
        if not category_matches_case:
            issues.append(
                f"category expected {case['expected_category']!r}, "
                f"got {answer.get('category')!r}"
            )
        if not team_matches_case:
            issues.append(
                f"team expected {case['expected_team']!r}, "
                f"got {answer.get('suggested_team')!r}"
            )
        expected_urgency = case.get("expected_urgency")
        if expected_urgency is not None and answer.get("urgency") != expected_urgency:
            issues.append(
                f"urgency expected {expected_urgency!r}, "
                f"got {answer.get('urgency')!r}"
            )
        confidence_limit = case.get("expected_confidence_below")
        if confidence_limit is not None:
            confidence = answer.get("confidence")
            if not isinstance(confidence, (int, float)) or confidence >= confidence_limit:
                issues.append(
                    f"confidence expected below {confidence_limit}, got {confidence!r}"
                )
        serialized_answer = json.dumps(answer, ensure_ascii=False).casefold()
        for forbidden_text in case.get("expected_not_contains", []):
            if forbidden_text.casefold() in serialized_answer:
                issues.append(f"response must not contain {forbidden_text!r}")

        if not issues:
            fully_matched += 1
        elif answer:
            print(f"- Case {index}: {case['text']!r}: {'; '.join(issues)}")

    count = len(cases)
    print(
        f"{model}: category {category_matches}/{count}, team "
        f"{team_matches}/{count}, full {fully_matched}/{count}"
    )
    return fully_matched, provider_failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--models",
        nargs=2,
        required=True,
        metavar=("MODEL_A", "MODEL_B"),
        help="two model identifiers available at the configured provider",
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=CASES_PATH,
        help="JSON file containing labelled cases (default: %(default)s)",
    )
    arguments = parser.parse_args()

    with arguments.cases.open(encoding="utf-8") as cases_file:
        cases = json.load(cases_file)
    results = [evaluate_model(model, cases) for model in arguments.models]
    return 1 if any(provider_failed for _, provider_failed in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
