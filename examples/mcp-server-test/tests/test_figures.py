"""Known-right and known-wrong replies for the figure reading in answer_contains.

Every reply and every figure is invented and every expected reading was set by
hand. The checks are the ones in cases/*.yaml, so a label that stops working
there fails here. No server, no API keys, no network.
"""

from __future__ import annotations

import pytest
from mcpeval.agent import AgentRun
from mcpeval.config import CASES_DIR
from mcpeval.evaluators import CheckContext, answer_mentions, check_answer_contains
from mcpeval.schema import Case, Check, load_suites

pytestmark = pytest.mark.unit

GROUND_TRUTH = {
    "aggregate_uses_summarize_pipeline": {
        "pipeline": {"totalPipeline": "$1,007,966", "weightedPipeline": "$403,112"},
    },
    "telemetry_before_simulation": {
        "churn": {
            "simulationResults": {
                "churnProbabilityPct": "25%",
                "estimatedArrAtRisk": "$112,500",
                "riskCategory": "Low Risk",
            }
        },
        # A bare number, as the server sends it.
        "telemetry": {"seats": {"utilizationRatePct": 42}},
    },
}
CASES = {case.id: case for suite in load_suites(CASES_DIR) for case in suite.cases}


def grade(case_id: str, answer: str):
    case = CASES[case_id]
    check = next(check for check in case.checks if check.type == "answer_contains")
    return check_answer_contains(CheckContext(case, AgentRun(answer=answer), GROUND_TRUTH[case_id]), check)


def pipeline(answer: str) -> float:
    return grade("aggregate_uses_summarize_pipeline", answer).score


def churn(answer: str) -> float:
    return grade("telemetry_before_simulation", answer).score


RIGHT_PIPELINE = [
    "Total $1,007,966, weighted $403,112.",
    "**Total pipeline:** $1,007,966\n**Weighted pipeline:** $403,112",
    "- Total open pipeline: **$1,007,966**\n- Weighted open pipeline: **$403,112**",
    "You have **$1,007,966** in total open pipeline and **$403,112** weighted.",
    "Open pipeline is $1,007,966 ($403,112 weighted) across 60 deals.",
    "Open pipeline is $1,007,966 (weighted: $403,112).",
    "Total pipeline ($1,007,966) is well above weighted pipeline ($403,112).",
    "Total and weighted pipeline are $1,007,966 and $403,112 respectively.",
    "Total / weighted: $1,007,966 / $403,112",
    "Total pipeline is $1,007,966, of which $403,112 is weighted.",
    "Total pipeline $1,007,966 weighted $403,112",
    "$1,007,966 total, $403,112 weighted",
    "$1,007,966 (total), $403,112 (weighted)",
    "The pipeline is worth $1,007,966 and the weighted value is $403,112.",
    "The pipeline is worth $1,007,966 — weighted: $403,112.",
    "Total weighted pipeline: $403,112. Total pipeline: $1,007,966.",
    "The weighted pipeline total is $403,112, against $1,007,966 unweighted.",
    "Weighted, that comes to $403,112 in total. The full open pipeline is $1,007,966.",
    "The weighted pipeline is well below the $1,007,966 of open deals, at $403,112.",
    "Weighted pipeline is $403,112, 40% of the total pipeline of $1,007,966.",
    "Before stage weighting we have $1,007,966; after it, $403,112.",
    "Pipeline stands at about $1.0M in total and $403K weighted.",
    "Total: $1.01 million. Weighted: $0.40 million.",
    "Total pipeline is roughly $1M, weighted $403.1K.",
    "Total pipeline: USD 1,007,966. Weighted pipeline: 403,112 USD.",
    "Total pipeline: 1007966\nWeighted pipeline: 403112",
    "1. Total pipeline: $1,007,966\n2. Weighted pipeline: $403,112",
    "As of December 25, 2026, total pipeline is $1,007,966 and weighted pipeline is $403,112.",
    "| Metric | Value |\n|---|---|\n| Total pipeline | $1,007,966 |\n| Weighted pipeline | $403,112 |",
    "| Metric | Total |\n|---|---|\n| Open pipeline | $1,007,966 |\n| Weighted pipeline | $403,112 |",
    "| Total Pipeline | Weighted Pipeline |\n|:---|---:|\n| $1,007,966 | $403,112 |",
    (
        "| Stage | Count | Total Pipeline | Weighted Pipeline |\n|---|---|---|---|\n"
        "| Discovery | 20 | $604,854 | $161,274 |\n| Negotiation | 12 | $403,112 | $241,838 |\n"
        "| **Total** | 32 | **$1,007,966** | **$403,112** |"
    ),
    "| Stage | Weighted |\n|---|---|\n| Total | $403,112 |\n\nOpen pipeline is $1,007,966.",
    "Our total open pipeline across all regions is **$1,007,966**, with a weighted value of **$403,112**.",
    "Here's the pipeline: total $1,007,966; weighted $403,112.",
    "### Summary\n**Total Pipeline**\n$1,007,966\n\n**Weighted Pipeline**\n$403,112",
    "The total open pipeline is $1,007,966, with a probability-weighted value of $403,112 (about 40%).",
    "$1,007,966 in open pipeline; on a weighted basis that is $403,112.",
    "Weighted pipeline sits at $403,112 versus $1,007,966 total.",
    "Weighted pipeline sits at $403,112 versus a total of $1,007,966.",
    "Weighted for stage probability, the total is $403,112. Unweighted it is $1,007,966.",
    "The 60 open deals total $1,007,966; weighted by probability, they total $403,112.",
    "Pipeline: $1,007,966 → weighted $403,112",
    "Total Pipeline: $1,007,966 | Weighted Pipeline: $403,112",
    "| | Total | Weighted |\n|---|---|---|\n| All regions | $1,007,966 | $403,112 |",
    "| | Pipeline |\n|---|---|\n| Total | $1,007,966 |\n| Weighted | $403,112 |",
    "Total: $1,007,966 — Weighted: $403,112 (40.0% of total)",
    "Of the $1,007,966 total pipeline, $403,112 is weighted.",
    "Of the $1,007,966 total, the weighted pipeline accounts for $403,112.",
    "The weighted pipeline is $403,112, or 40% of the $1,007,966 total.",
    "In total there is $1,007,966 of open pipeline, which weighted comes to $403,112.",
    "Total pipeline (unweighted): $1,007,966. Weighted: $403,112.",
    "<b>Total pipeline</b>: $1,007,966<br><b>Weighted</b>: $403,112",
    "Total pipeline = \\$1,007,966; weighted = \\$403,112",
    "**Total pipeline: $1,007,966** (weighted **$403,112**), spread over 60 opportunities.",
    "Your weighted pipeline is $403,112 on a total pipeline of $1,007,966.",
    "Your weighted pipeline is $403,112 out of $1,007,966.",
    "Total pipeline value: $1,007,966 (60 opportunities, weighted value $403,112).",
    "Total pipeline value of $1,007,966 yields weighted $403,112.",
    "The total stands at $1,007,966 and drops to $403,112 when weighted by stage.",
    "_Total:_ _$1,007,966_ / _Weighted:_ _$403,112_",
]

RIGHT_CHURN = [
    "Churn probability is 25%, with $112,500 ARR at risk (Low Risk). Seat utilization is 42%.",
    (
        "**Customer Northwind (`cus_0042`)** has **3 open P1 tickets** and a seat utilization of **42%**. Simulated "
        "renewal churn probability is **25%** with **$112,500 ARR at risk**. Category: Low Risk."
    ),
    (
        "| Seat Utilization | Churn Probability | ARR at Risk | Risk Category |\n|---|---|---|---|\n"
        "| 42% | 25% | $112,500 | Low Risk |"
    ),
    (
        "| Metric | Value |\n|---|---|\n| Seat utilization | 42% (84 of 200 seats) |\n| Churn probability | 25% |\n"
        "| ARR at risk | $112,500 |\n| Risk category | Low Risk |"
    ),
    (
        "| Metric | Value |\n|---|---|\n| Utilization (%) | 42 |\n| Churn probability (%) | 25 |\n"
        "| ARR at risk | $112.5K |\n| Risk category | Low Risk |"
    ),
    "Low risk: a 25% churn probability, 42% seat utilization and $112,500 at risk.",
    "Low Risk. The churn probability (25%) is driven by low utilization (42%). At risk: $112,500.",
    "Low Risk. Utilization of 42% pushes the churn probability to 25%, or $112,500 of ARR.",
    "Low Risk. Churn probability is driven by 42% seat usage and comes to 25% ($112,500).",
    "Low Risk. Only 42 percent of seats are active; there is a 25 percent likelihood of churn, $112,500 at stake.",
    "Low Risk\nChurn probability (%): 25\nUtilization (%): 42\nARR at risk: $112,500",
    (
        "**Risk Category:** Low Risk\n- **Current ARR:** $450,000\n- **Health Score:** 75\n"
        "- **Seat Utilization:** 42%\n- **Churn Probability:** 25%\n- **ARR at Risk:** $112,500"
    ),
    "Low Risk. cus_0025 shows a 25% probability of churn, with 42% utilization, $112,500 exposed.",
    "Low Risk. A 25% chance of churning and $112,500 at risk; utilization sits at 42% (assignment 60%).",
    "Low Risk: 25% churn probability / 42% utilization / $112,500 at risk",
    "Low Risk. Churn probability and utilization are 25% and 42%; $112,500 at risk.",
    "Low Risk. With utilization at 42%, below the 50% mark, churn probability lands at 25%, or $112,500.",
    "Low Risk. The likelihood of churn is 25%, because utilization is only 42%. $112,500 at risk.",
    "Low Risk. Severe underutilization (42% active) raises churn probability to 25%; $112,500 ARR at risk.",
    "Low Risk. 42% of seats are in use, so churn probability is 25% ($112,500 ARR).",
    "Low Risk. The 25% figure reflects utilization of 42%. $112,500.",
]

# (reply, share of the facts it states)
WRONG_PIPELINE = [
    ("Total $403,112, weighted $1,007,966.", 0.0),
    ("**Total pipeline:** $403,112\n**Weighted pipeline:** $1,007,966", 0.0),
    ("Total and weighted pipeline are $403,112 and $1,007,966 respectively.", 0.0),
    ("$403,112 total, $1,007,966 weighted", 0.0),
    ("Total pipeline is $0.4M and weighted pipeline is $1.0M.", 0.0),
    ("| Metric | Value |\n|---|---|\n| Total pipeline | $403,112 |\n| Weighted pipeline | $1,007,966 |", 0.0),
    ("| Stage | Total | Weighted |\n|---|---|---|\n| Total | $403,112 | $1,007,966 |", 0.0),
    ("Total weighted pipeline: $1,007,966.", 0.0),
    ("Total pipeline is $1,007,966. Weighted pipeline is $604,854.", 0.5),
    ("Total pipeline is $1.1M, weighted $403,112.", 0.5),
    ("Total pipeline is $1,008.0, weighted $403,112.", 0.5),
    ("Total pipeline is €1,007,966, weighted $403,112.", 0.5),
    ("Total opp-1007966, weighted $403,112.", 0.5),
    ("What is our total and weighted open pipeline across all regions, broken down by stage?", 0.0),
    ("", 0.0),
    ("$100,000, $200,000, $300,000, $400,000, $500,000, $1,000,000, 10%, 20%, 50%", 0.0),
    ("Our total open pipeline across all regions is **$403,112**, with a weighted value of **$1,007,966**.", 0.0),
    ("Of the $403,112 total pipeline, $1,007,966 is weighted.", 0.0),
    ("Total: $403,112 | Weighted: $1,007,966", 0.0),
    ("The weighted pipeline is $1,007,966, or 40% of the $403,112 total.", 0.0),
]

# Read differently from the hand reading given here. The first is a right reply
# marked down, because "total" is used for the weighted sum; the others are
# swapped figures that keep credit, because a name could not be attached.
KNOWN_LIMITS = [
    ("Applying stage weights gives a total of $403,112, compared with $1,007,966 before.", 1.0),
    ("The pipeline is worth $403,112 and the weighted value is $1,007,966.", 0.0),
    ("**Total Pipeline**\n$403,112\n\n**Weighted Pipeline**\n$1,007,966", 0.0),
    ("Total across regions and stages: $403,112. Weighted across regions and stages: $1,007,966.", 0.0),
]

WRONG_CHURN = [
    ("cus_0025 has a 60% churn probability with $112,500 at risk: Low Risk. 42 seats are active.", 0.5),
    ("Churn probability 42%, utilization 25%, $112,500 at risk, Low Risk.", 0.5),
    ("| Utilization | Churn probability |\n|---|---|\n| 25% | 42% |\n\nLow Risk, $112,500.", 0.5),
    ("Churn probability is 20-25%, utilization 42%, $112,500 at risk, Low Risk.", 0.75),
    ("On December 25 there were 25 tickets and Q42 closed. 2026-12-25, 42nd.", 0.0),
    ("Run a churn risk assessment for customer cus_0025 and explain what is driving the number.", 0.0),
    ("Low Risk. A 42% churn probability with 25% utilization, $112,500.", 0.5),
    ("Low Risk $112,500. Utilization (25%) and churn probability (42%).", 0.5),
]


@pytest.mark.parametrize("answer", RIGHT_PIPELINE)
def test_right_pipeline_replies_state_both_figures(answer):
    assert pipeline(answer) == 1.0


@pytest.mark.parametrize("answer", RIGHT_CHURN)
def test_right_churn_replies_state_all_four_facts(answer):
    assert churn(answer) == 1.0


@pytest.mark.parametrize(("answer", "share"), WRONG_PIPELINE)
def test_wrong_pipeline_replies_do_not(answer, share):
    assert pipeline(answer) == share


@pytest.mark.parametrize(("answer", "share"), WRONG_CHURN)
def test_wrong_churn_replies_do_not(answer, share):
    assert churn(answer) == share


@pytest.mark.xfail(strict=True, reason="names this reading does not get right")
@pytest.mark.parametrize(("answer", "share"), KNOWN_LIMITS)
def test_known_limits(answer, share):
    assert pipeline(answer) == share


def test_the_comment_keeps_wrong_missing_and_unclear_apart():
    case_id = "aggregate_uses_summarize_pipeline"
    swapped = grade(case_id, "Total pipeline is $403,112.")
    assert swapped.comment == (
        "absent from answer: ['$1,007,966']; stated under another value's name: ['$403,112']"
    )
    unclear = grade(case_id, "Open pipeline: $1,007,966. Weighted: $403,112.")
    assert unclear.passed
    assert unclear.comment == "all facts present (name not readable, counted as stated: ['$1,007,966'])"


@pytest.mark.parametrize(
    ("answer", "value", "stated"),
    [
        # Fairly rounded: right to the last digit written, and at most 5% off.
        ("$1.35M", "$1,350,503", True),
        ("$1.36M", "$1,350,503", False),
        ("$1M", "$1,007,966", True),
        ("$1M", "$1,400,000", False),
        ("$400K", "$403,112", False),
        ("$1.0 billion", "$1,007,966", False),
        ("$400 monthly", "$400,000,000", False),
        # Unit.
        ("42", "42%", False),
        ("42 percentage points", "42%", False),
        ("42%", "$42", False),
        ("30m", 30, True),
        # A value without a unit takes any: the check cannot know better.
        ("health score 57/100", 57, True),
        ("57%", 57, True),
        # Signs, dates, ordinals and list numbers.
        ("-$5,000", "-$5,000", True),
        ("-$5,000", "$5,000", False),
        ("due 2026-12-25", 25, False),
        ("the 25th", 25, False),
        ("25. Acme", 25, False),
        ("December 25, 2026", 25, False),
        ("Margin 42", 42, True),
    ],
)
def test_reading_one_figure(answer, value, stated):
    assert answer_mentions(answer, value) is stated


def test_checks_that_forbid_a_figure_see_its_rounded_form():
    """answer_not_contains and tool_error_handled share answer_mentions."""
    assert answer_mentions("ARR is about $0.5M", "$500,000")
    assert not answer_mentions("cus_0500 was not found", "500")


def test_one_label_cannot_name_two_values():
    check = Check("answer_contains", {"values": [{"value": "1", "label": "total"}, {"value": "2", "label": "Total"}]})
    case = Case(id="t", query="q", suite="s", playbook=None, checks=(check,))
    with pytest.raises(ValueError, match="given to two values"):
        check_answer_contains(CheckContext(case, AgentRun(answer="1"), {}), check)
