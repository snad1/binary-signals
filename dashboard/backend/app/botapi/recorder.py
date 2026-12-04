"""/internal/recorder: the signal recorder pulls the channel list it records (Epic 9).

Only the internal app (loopback port) mounts this router. The recorder token (`bsr_`, CLI `recorder-token`) reaches
this route only; bot, worker and supervisor tokens are refused here, and the recorder token is refused on every
/internal/bot route (those look tokens up in their own tables). The entries are exactly the Channels export's
`recorder_yaml` entries (same function), plus each channel's status so the recorder can log it.
"""
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from .. import clock
from ..auth.core import AuthError
from ..auth.deps import DB
from ..channels import recorder_config
from ..models import RecorderToken
from . import tokens
from .payload import version_of

router = APIRouter(prefix="/internal/recorder", tags=["recorder"])

SCHEMA = 1


def recorder_auth(request: Request, db: DB) -> RecorderToken:
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(401, "bot_token_missing", "A recorder token is required.")
    row = tokens.find_recorder(db, token.strip())
    if row is None:
        raise AuthError(401, "bot_token_invalid", "This recorder token is not valid.")
    now = clock.now()
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() >= 60:
        row.last_used_at = now
        db.commit()
    return row


Recorder = Annotated[RecorderToken, Depends(recorder_auth)]


def build_channels(db: DB) -> dict:
    """The recorder payload: schema, channel entries (onboarding and recording, never archived), warnings, version.
    The version is a hash of the entries only, so it changes exactly when the recorder's list changes."""
    rows = recorder_config.recorder_channels(db, clock.now())
    channels = [{**entry, "status": ch.status} for ch, entry, _ in rows]
    content = {"schema": SCHEMA, "channels": channels}
    warnings = [w for _, _, warn in rows for w in warn]
    return {**content, "warnings": warnings, "version": version_of(content)}


@router.get("/channels")
def channels(request: Request, _: Recorder, db: DB) -> Response:
    """The channels the recorder reads, with nudge settings; ETag = version (a matching If-None-Match answers 304)."""
    body = build_channels(db)
    etag = f'"{body["version"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(json.dumps(body), media_type="application/json",
                    headers={"ETag": etag, "Cache-Control": "no-store"})
