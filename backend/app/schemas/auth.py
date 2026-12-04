from typing import Optional
from pydantic import BaseModel, EmailStr, Field

# --- Supabase Auth (Staff / Doctor) Schemas ---

class UserRegister(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=6, description="Password must be at least 6 characters")
    full_name: str
    role: str = Field(default="doctor", description="User role: doctor | receptionist | admin")
    specialization: Optional[str] = Field(default=None, description="Ayurvedic / Allopathic specialization")

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class UserProfile(BaseModel):
    id: str
    email: EmailStr
    full_name: Optional[str] = None
    role: str = "doctor"
    specialization: Optional[str] = None

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserProfile

