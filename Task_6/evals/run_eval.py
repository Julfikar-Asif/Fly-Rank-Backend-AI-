"""Run the hand-labelled triage evaluation against a live API endpoint."""

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


CASES_PATH = Path(__file__).with_name("cases.json")
DEFAULT_ENDPOINT = os.getenv("TRIAGE_API_URL", "http://127.0.0.1:8000/triage")


def request_triage(endpoint: str, text: str, timeout: float) -> tuple[int, dict[str, object]]:
    """Call the API once and preserve JSON error responses for the failure report."""
    body = json.dumps({"text": text}).encode("utf-8")
    request = Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            status_code = response.status
            response_body = response.read()
    except HTTPError as error:
        status_code = error.code
        response_body = error.read()

    try:
        parsed = json.loads(response_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    return status_code, parsed


def evaluate(
    endpoint: str,
    timeout: float = 60.0,
    cases_path: Path = CASES_PATH,
) -> int:
    """Report key-field accuracy and every case that missed its expected output."""
    with cases_path.open(encoding="utf-8") as cases_file:
        cases = json.load(cases_file)

    category_matches = 0
    team_matches = 0
    fully_matched = 0
    failed_cases: list[dict[str, object]] = []

    for index, case in enumerate(cases, start=1):
        try:
            status_code, answer = request_triage(endpoint, case["text"], timeout)
        except OSError as error:
            print(f"Could not reach {endpoint}: {error}", file=sys.stderr)
            return 1

        issues = []
        if status_code != 200:
            issues.append(f"HTTP {status_code}: {answer.get('detail', answer.get('error', 'request failed'))}")

        category_matches_case = answer.get("category") == case["expected_category"]
        team_matches_case = answer.get("suggested_team") == case["expected_team"]
        if category_matches_case:
            category_matches += 1
        else:
            issues.append(
                f"category expected {case['expected_category']!r}, "
                f"got {answer.get('category')!r}"
            )
        if team_matches_case:
            team_matches += 1
        else:
            issues.append(
                f"suggested_team expected {case['expected_team']!r}, "
                f"got {answer.get('suggested_team')!r}"
            )

        expected_urgency = case.get("expected_urgency")
        if expected_urgency is not None and answer.get("urgency") != expected_urgency:
            issues.append(
                f"urgency expected {expected_urgency!r}, got {answer.get('urgency')!r}"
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
        else:
            failed_cases.append(
                {
                    "case": index,
                    "input": case["text"],
                    "issues": issues,
                }
            )

    count = len(cases)
    category_accuracy = category_matches / count * 100 if count else 0
    team_accuracy = team_matches / count * 100 if count else 0
    print(f"Fully matching cases: {fully_matched}/{count}")
    print(f"Category accuracy (key field): {category_matches}/{count} ({category_accuracy:.1f}%)")
    print(f"Suggested-team accuracy: {team_matches}/{count} ({team_accuracy:.1f}%)")
    print("Failed cases:")
    if failed_cases:
        for failure in failed_cases:
            print(
                f"- Case {failure['case']}: {failure['input']!r}: "
                f"{'; '.join(failure['issues'])}"
            )
    else:
        print("- None")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--endpoint",
        default=DEFAULT_ENDPOINT,
        help="triage endpoint URL (default: %(default)s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="per-request timeout in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=CASES_PATH,
        help="JSON file containing labelled cases (default: %(default)s)",
    )
    arguments = parser.parse_args()
    return evaluate(arguments.endpoint, arguments.timeout, arguments.cases)


if __name__ == "__main__":
    raise SystemExit(main())
