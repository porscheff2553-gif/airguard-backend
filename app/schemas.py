"""Request bodies."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, EmailStr, Field, StringConstraints

from .air import Sensitivity

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Login(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)


class Signup(Login):
    name: Name


# In the two PATCH bodies, defaults only mark a field as optional: omitted fields are left unchanged.
class ProfilePatch(BaseModel):
    age: int = Field(default=34, ge=1, le=120)
    outdoorHours: float = Field(default=4, ge=0, le=24)


class SettingsPatch(BaseModel):
    sensitivity: Sensitivity = "standard"
    haptic: Literal["vibration", "led", "both"] = "vibration"
    units: Literal["metric", "imperial"] = "metric"
    btConnected: bool = False


class ReadingIn(BaseModel):
    pm25: float = Field(ge=0, le=2000)
    heartRate: int | None = Field(default=None, ge=1, le=300)
    battery: int | None = Field(default=None, ge=0, le=100)
    location: Name | None = None
    recordedAt: AwareDatetime | None = None
