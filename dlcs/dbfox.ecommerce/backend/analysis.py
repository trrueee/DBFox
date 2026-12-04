"""Deterministic comparison; missing observations never become invented sales."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

from dbfox_dlc_api import DataFramePage

from .contracts import (
    MAX_DETAIL_ROWS, CompareInput, ComparisonReport, DimensionFinding,
    ComparisonTotals, QualityIssue, SourceRead, SourceSelection,
)


def _money(value: object) -> Decimal:
    # Binary floats have already lost their original decimal provenance.
    # Data queries can expose exact decimal amounts as text or integer units.
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("Amounts must be exact decimal text or integer major units")
    if isinstance(value, str) and (len(value) > 64 or value != value.strip()):
        raise ValueError("Invalid decimal amount")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError("Invalid decimal amount") from None
    if not amount.is_finite() or abs(amount) > Decimal("1000000000000000000"):
        raise ValueError("Amount outside the supported range")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Amounts must use at most two decimal places")
    return amount


def _format(amount: Decimal) -> str:
    return format(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def _rate(actual: Decimal, target: Decimal) -> str | None:
    return _format(actual * 100 / target) if target else None


def money_value(value: object, unit: str) -> Decimal:
    amount = _money(value)
    if unit == "minor":
        if amount != amount.to_integral_value():
            raise ValueError("Minor units must be whole numbers")
        amount /= 100
    return amount


def _values(page: DataFramePage, selection: SourceSelection, request: CompareInput, source: str):
    issues: list[QualityIssue] = []
    selected = selection.model_dump(exclude={"artifact_id", "amount_unit", "scope_basis"}, exclude_none=True)
    fields = {field.key: field.values for field in page.fields}
    missing = set(selected.values()) - fields.keys()
    for field in sorted(missing):
        issues.append(QualityIssue(code="MISSING_COLUMN", severity="error", source=source,
                                   field=field, message="缺少映射列，请重新选择字段。"))
    if missing:
        return {}, issues
    if selection.scope_basis == "declared":
        issues.append(QualityIssue(code="DECLARED_SCOPE", severity="warning", source=source,
            message=f"{'实际' if source == 'actual' else '目标'}来源按声明的币种与期间比较；未从来源行核验这两项口径。"))
    values: dict[str, Decimal] = {}
    for index in range(page.returned_row_count):
        row = {name: fields[column][index] for name, column in selected.items()}
        dimension = row["dimension"]
        code, message = "", ""
        if not isinstance(dimension, str) or not dimension.strip() or len(dimension) > 256:
            code, message = "INVALID_DIMENSION", "维度必须是非空文本；请保留商品编码的文本格式。"
        elif dimension != dimension.strip():
            code, message = "UNCLEAN_DIMENSION", "维度包含首尾空白，请先清理后再比较。"
        elif dimension in values:
            code, message = "DUPLICATE_DIMENSION", "同一维度出现多行，请按约定粒度聚合，避免重复计算。"
        elif selection.scope_basis == "columns" and row["currency"] != request.currency:
            code, message = "CURRENCY_MISMATCH", "币种与比较口径不一致，不能直接相加。"
        elif selection.scope_basis == "columns" and (row["period_start"] != request.period_start.isoformat()
              or row["period_end_exclusive"] != request.period_end_exclusive.isoformat()):
            code, message = "PERIOD_MISMATCH", "来源期间与比较期间不一致，请统一起止边界。"
        else:
            try:
                amount = money_value(row["amount"], selection.amount_unit)
                if source == "target" and amount < 0:
                    raise ValueError("Negative target")
                values[dimension] = amount
            except ValueError:
                code, message = "INVALID_AMOUNT", "金额缺失、格式不精确、超出范围或目标为负，请先核对来源。"
        if code and len(issues) < 24:
            issues.append(QualityIssue(code=code, severity="error", source=source,
                                       row=index + 1, message=message))
    return values, issues


def compare(request: CompareInput, actual: DataFramePage, target: DataFramePage,
            sources: tuple[SourceRead, SourceRead]) -> ComparisonReport:
    with localcontext() as arithmetic:
        arithmetic.prec = 50
        actual_values, actual_issues = _values(actual, request.actual, request, "actual")
        target_values, target_issues = _values(target, request.target, request, "target")
        all_issues = [*actual_issues, *target_issues]
        issues = sorted(all_issues, key=lambda issue: issue.severity != "error")[:24]
        if any(issue.severity == "error" for issue in all_issues):
            return ComparisonReport(status="blocked", request=request, sources=sources, issues=issues)
        dimensions = set(actual_values) | set(target_values)
        matched = set(actual_values) & set(target_values)
        if not dimensions:
            issues.append(QualityIssue(code="EMPTY_SOURCES", severity="error", source="comparison",
                                       message="来源没有可比较的数据，请确认查询范围。"))
            return ComparisonReport(status="blocked", request=request, sources=sources, issues=issues)
        if matched != dimensions:
            issues.append(QualityIssue(code="INCOMPLETE_COVERAGE", severity="warning", source="comparison",
                                       message="部分维度只有单侧数据，达成率仅按双侧可比范围计算。"))
        if any(value == 0 for value in target_values.values()):
            issues.append(QualityIssue(code="ZERO_TARGET", severity="warning", source="target",
                                       message="零目标不计算达成率，金额差异仍保留。"))
        totals, rows = comparison_numbers(actual_values, target_values)
        return ComparisonReport(status="partial" if matched != dimensions else "ready", request=request,
                                sources=sources, issues=issues, totals=totals, findings=rows[:MAX_DETAIL_ROWS],
                                omitted_groups=max(0, len(rows) - MAX_DETAIL_ROWS))


def comparison_numbers(actual_values: dict[str, Decimal], target_values: dict[str, Decimal]):
    with localcontext() as arithmetic:
        arithmetic.prec = 50
        dimensions = set(actual_values) | set(target_values)
        matched = set(actual_values) & set(target_values)
        rows = []
        for dimension in dimensions:
            a, t = actual_values.get(dimension), target_values.get(dimension)
            comparable = a is not None and t is not None
            rows.append(DimensionFinding(
                dimension=dimension, actual=_format(a) if a is not None else None,
                target=_format(t) if t is not None else None,
                gap=_format(a - t) if comparable else None,
                shortfall=_format(max(t - a, Decimal(0))) if comparable else None,
                attainment_percent=_rate(a, t) if comparable else None,
                status="comparable" if comparable else ("missing_actual" if a is None else "missing_target"),
            ))
        rows.sort(key=lambda row: (-Decimal(row.shortfall or "0"), row.dimension))
        a = sum((actual_values[key] for key in matched), Decimal(0))
        t = sum((target_values[key] for key in matched), Decimal(0))
        totals = ComparisonTotals(
            observed_actual=_format(sum(actual_values.values(), Decimal(0))),
            observed_target=_format(sum(target_values.values(), Decimal(0))),
            comparable_actual=_format(a), comparable_target=_format(t), comparable_gap=_format(a - t),
            attainment_percent=_rate(a, t), comparable_groups=len(matched), total_groups=len(dimensions),
        )
        return totals, rows
