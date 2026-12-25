# -*- coding: utf-8 -*-
"""API bodies accept only explicitly declared fields."""
from __future__ import annotations

from typing import Annotated

from fastapi import Path, Query
from pydantic import BaseModel, ConfigDict


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# The sites a person can connect their own account of: Yandex Eda and Wildberries (services.py, screens.py).
SERVICES = ("eda", "wb")

# Row ids and offsets from a path or a query: the database's integers end at 2**63 (SQLite raises OverflowError past
# it, PostgreSQL a DataError), so a bigger number is refused here instead of crashing the request.
MAX_ROW_NUMBER = 2**31 - 1
RowId = Annotated[int, Path(ge=1, le=MAX_ROW_NUMBER)]
Offset = Annotated[int, Query(ge=0, le=MAX_ROW_NUMBER)]
