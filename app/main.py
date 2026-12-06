from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
import json
from pathlib import Path
from bot import run_bot
from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client
from pydantic import BaseModel
import os
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI()

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CallRequest(BaseModel):
    phone_number: str


def get_server_domain(request: Request) -> str:
    """Resolve public domain from SERVER_DOMAIN, Render env, or request headers."""
    domain = (
        os.getenv("SERVER_DOMAIN")
        or os.getenv("RENDER_EXTERNAL_HOSTNAME")
        or request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    ).strip()
    for prefix in ("https://", "http://", "wss://", "ws://"):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
    return domain.rstrip("/")


def is_https(request: Request) -> bool:
    if os.getenv("SERVER_DOMAIN") or os.getenv("RENDER_EXTERNAL_HOSTNAME"):
        return True
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip().lower() == "https"


def twiml_stream_response(request: Request) -> Response:
    server_domain = get_server_domain(request)
    ws_scheme = "wss" if is_https(request) else "ws"
    return Response(
        content=f"""
        <Response>
            <Connect>
                <Stream url="{ws_scheme}://{server_domain}/ws"/>
            </Connect>
        </Response>
    """,
        media_type="application/xml",
    )


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root(request: Request):
    return twiml_stream_response(request)


@app.post("/")
async def root_post(request: Request):
    return twiml_stream_response(request)


@app.get("/ui")
async def ui():
    return FileResponse(BASE_DIR / "index.html")


@app.get("/playback")
async def playback():
    return FileResponse(BASE_DIR / "playback.html")


@app.get("/audio")
async def audio():
    """Serve the recording audio file"""
    audio_path = BASE_DIR / "recordings" / "audio.mpeg"
    if not audio_path.exists():
        return JSONResponse(
            {"error": "Recording not found. Place your audio.mpeg file at recordings/audio.mpeg"},
            status_code=404,
        )
    return FileResponse(
        audio_path,
        media_type="audio/mpeg",
        headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.websocket("/ws")
async def websocket(websocket: WebSocket):
    await websocket.accept()

    data = await websocket.receive_text()
    message = json.loads(data)

    if message.get("event") == "connected":
        data = await websocket.receive_text()
        message = json.loads(data)

    stream_sid = message["start"]["streamSid"]
    call_sid = message["start"]["callSid"]

    await run_bot(stream_sid, call_sid, websocket)


@app.post("/call")
async def make_call(request: CallRequest, http_request: Request):
    account_sid = (os.getenv("TWILIO_ACCOUNT_SID") or "").strip()
    auth_token = (os.getenv("TWILIO_AUTH_TOKEN") or "").strip()
    from_number = (os.getenv("TWILIO_PHONE_NUMBER") or "").strip()
    if not all([account_sid, auth_token, from_number]):
        raise HTTPException(
            status_code=500,
            detail="Twilio environment variables are not configured",
        )

    client = Client(account_sid, auth_token)

    server_domain = get_server_domain(http_request)
    http_scheme = "https" if is_https(http_request) else "http"
    try:
        call = client.calls.create(
            to=request.phone_number.strip(),
            from_=from_number,
            url=f"{http_scheme}://{server_domain}/",
        )
    except TwilioRestException as exc:
        status_code = exc.status if isinstance(exc.status, int) and 400 <= exc.status < 500 else 502
        raise HTTPException(status_code=status_code, detail=exc.msg or str(exc))

    return {"status": "calling", "sid": call.sid}
