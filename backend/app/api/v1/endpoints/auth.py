from fastapi import APIRouter, Depends, HTTPException, status
from app.db import get_supabase_client
from app.api.deps import get_current_user
from app.schemas.auth import (
    UserRegister,
    UserLogin,
    TokenResponse,
    UserProfile,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])

@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register_staff(user_in: UserRegister):
    """
    Registers a new Healthcare Provider (Doctor/Staff) using Supabase Auth.
    """
    supabase = get_supabase_client()
    
    # Store custom metadata (full_name, role, specialization) in user_metadata
    user_metadata = {
        "full_name": user_in.full_name,
        "role": user_in.role,
        "specialization": user_in.specialization or "Ayurvedic Medicine"
    }
    
    try:
        signup_credentials = {
            "email": str(user_in.email),
            "password": str(user_in.password),
            "options": {
                "data": user_metadata
            }
        }
        response = supabase.auth.sign_up(signup_credentials)  # type: ignore
        
        user = response.user
        session = response.session
        
        if user is None or session is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User registration initiated. Please confirm email or check Supabase auth settings."
            )
            
        user_email: str = user.email or str(user_in.email)
        profile = UserProfile(
            id=str(user.id),
            email=user_email,
            full_name=user_in.full_name,
            role=user_in.role,
            specialization=user_in.specialization
        )
        
        return TokenResponse(
            access_token=session.access_token,
            token_type="bearer",
            user=profile
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Registration failed: {str(e)}"
        )

@router.post("/login", response_model=TokenResponse)
async def login_staff(credentials: UserLogin):
    """
    Authenticates Healthcare Staff using Supabase Auth and returns JWT Bearer token.
    """
    supabase = get_supabase_client()
    try:
        credentials_dict = {
            "email": str(credentials.email),
            "password": str(credentials.password)
        }
        response = supabase.auth.sign_in_with_password(credentials_dict)  # type: ignore
        
        user = response.user
        session = response.session
        
        if user is None or session is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password"
            )
            
        metadata = user.user_metadata or {}
        user_email: str = user.email or str(credentials.email)
        profile = UserProfile(
            id=str(user.id),
            email=user_email,
            full_name=metadata.get("full_name", "Healthcare Staff"),
            role=metadata.get("role", "doctor"),
            specialization=metadata.get("specialization")
        )
        
        return TokenResponse(
            access_token=session.access_token,
            token_type="bearer",
            user=profile
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Authentication failed: {str(e)}"
        )

@router.post("/logout")
async def logout(current_user: UserProfile = Depends(get_current_user)):
    """
    Revokes active session for current user.
    """
    try:
        supabase = get_supabase_client()
        supabase.auth.sign_out()
    except Exception:
        pass  # Graceful fallback if session already cleared locally
    return {"success": True, "message": "Successfully logged out"}

@router.get("/me", response_model=UserProfile)
async def get_my_profile(current_user: UserProfile = Depends(get_current_user)):
    """
    Returns current authenticated user profile & metadata.
    """
    return current_user

