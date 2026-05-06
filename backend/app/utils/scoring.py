from typing import Iterable


def is_thesis_rule_code(rule_code: object) -> bool:
    normalized = str(rule_code or '').strip().upper()
    return normalized.startswith('HC') or normalized.startswith('SC')


def sum_thesis_rule_penalty_points(rules: Iterable[object]) -> int:
    total = 0

    for rule in rules:
        if isinstance(rule, dict):
            rule_code = rule.get('rule_code')
            penalty_points = rule.get('penalty_points', 0)
        else:
            rule_code = getattr(rule, 'rule_code', None)
            penalty_points = getattr(rule, 'penalty_points', 0)

        if not is_thesis_rule_code(rule_code):
            continue

        total += int(penalty_points or 0)

    return int(total)


def compute_constraint_satisfaction_rate(
    *,
    evaluated_count: int,
    hard_violation_count: int,
    total_penalty_points: int,
    max_penalty_points: int,
) -> float:
    """Compute CSR from point score scaled by hard-violation density.

    The base score remains the existing point formula. Hard violations then
    scale that score down in proportion to how many evaluated items they affect.
    This keeps hard constraints dominant without collapsing mixed schedules to
    an automatic zero unless every evaluated item has a hard violation.
    """

    if int(evaluated_count) <= 0:
        return 0.0

    if int(max_penalty_points) <= 0:
        base_csr = 100.0
    else:
        base_csr = (
            float(int(max_penalty_points) - int(total_penalty_points))
            / float(int(max_penalty_points))
        ) * 100.0
        base_csr = max(0.0, min(100.0, float(base_csr)))

    hard_factor = max(
        0.0,
        min(
            1.0,
            (float(int(evaluated_count)) - float(int(hard_violation_count)))
            / float(int(evaluated_count)),
        ),
    )
    csr = float(base_csr) * float(hard_factor)
    return max(0.0, min(100.0, float(csr)))
