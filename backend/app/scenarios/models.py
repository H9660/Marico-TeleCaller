"""Test-scenario catalogue (ADR-002 + amendment).

Holds the workbook's `Call_Scenarios` (source WORKBOOK) and project-authored `EX`
scenarios (source PROJECT). It is test data for fixtures and coverage reporting; the
runtime agent never reads it and no scenario is ever exposed as a tool.
"""

from sqlalchemy import ARRAY, CheckConstraint, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CallScenario(Base):
    __tablename__ = "call_scenarios"
    __table_args__ = (CheckConstraint("source IN ('WORKBOOK', 'PROJECT')", name="source_known"),)

    scenario_id: Mapped[str] = mapped_column(String(16), primary_key=True)  # CS01, EX01, ...
    name: Mapped[str] = mapped_column(String(128))
    setup: Mapped[str] = mapped_column(Text)
    expected_behaviour: Mapped[str] = mapped_column(Text)
    pass_criteria: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16))
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text))
