import pytest
from app.application.requirements import normalize
from app.contracts.trips import BudgetLimit
from app.persistence.repository import Conflict


def test_explicit_constraints_are_not_soft_preferences(sample):
    req = normalize(sample[0], "每天步行不超过5公里，不吃海鲜，必须保留西湖。")
    assert {(c.kind, c.value) for c in req.hard_constraints} == {("max_walking_km", "5"), ("dietary", "不吃海鲜"), ("keep", "西湖")}


def test_budget_basis_is_explicit(sample):
    assert normalize(sample[0], "每人当地预算不超过2000元").budget == BudgetLimit(amount=2000, basis="per_person")


def test_conflicting_form_and_text_budget(sample):
    req = sample[0]
    req.budget = BudgetLimit(amount=1000)
    with pytest.raises(Conflict): normalize(req, "预算上限2000元")


def test_preferences_do_not_invent_constraints(sample):
    assert normalize(sample[0], "喜欢博物馆，希望轻松一点。").hard_constraints == []


def test_repeated_constraints_are_idempotent(sample):
    req = normalize(sample[0], "必须排除故宫。")
    assert normalize(req, "必须排除故宫。") == req
