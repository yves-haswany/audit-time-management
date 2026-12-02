from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1)


class SuperAdminLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1)


class LoginResponse(BaseModel):
    token: str
    employee: dict


class CompanySelectionIn(BaseModel):
    company_id: int = Field(gt=0)

class HoldingSelectionIn(BaseModel):
    holding_company_id: int = Field(gt=0)


class SubsidiarySelectionIn(BaseModel):
    company_id: int = Field(gt=0)
