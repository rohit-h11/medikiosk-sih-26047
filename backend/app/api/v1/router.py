from fastapi import APIRouter
from app.api.v1.endpoints import auth, abdm, ocr, audio, dialogue, interview, voice, mobile_upload, kiosk, speech_stream, patient_auth
from app.api.v1.endpoints import patient_history

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(patient_auth.router)
api_router.include_router(abdm.router)
api_router.include_router(ocr.router)
api_router.include_router(audio.router)
api_router.include_router(dialogue.router)
api_router.include_router(interview.router)
api_router.include_router(voice.router)
api_router.include_router(mobile_upload.router)
api_router.include_router(kiosk.router)
api_router.include_router(speech_stream.router)
api_router.include_router(patient_history.router)

