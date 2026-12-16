from typing import Literal, Optional

from pydantic import BaseModel, Field

Severity = Literal["Low", "Medium", "High"]
Status = Literal["Pending", "In Progress", "Completed"]


class MaintenanceCreate(BaseModel):
    component: str = Field(min_length=1, max_length=80)
    issue: str = Field(min_length=1, max_length=200)
    recommendation: str = Field(default="", max_length=1000)
    severity: Severity = "Medium"
    drone_id: str = "DRONE-01"
    # "operator" for manual tasks; later "ml-model" / "rule" for generated ones.
    source: str = Field(default="operator", max_length=40)


class MaintenanceUpdate(BaseModel):
    status: Optional[Status] = None
    severity: Optional[Severity] = None
    recommendation: Optional[str] = Field(default=None, max_length=1000)
