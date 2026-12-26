"""Public contact form: POST /contact mails the message to the configured address."""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.accounts import security
from backend.accounts.deps import client_ip, csrf_protect, get_config, get_factory, get_mailer, rate_limit
from backend.core.settings import get_settings

log = logging.getLogger("metis.contact")
router = APIRouter(tags=["contact"])

_EMAIL_OK = re.compile(r"^[^@\s<>(),;:\\\"]+@[^@\s<>(),;:\\\"]+\.[^@\s<>(),;:\\\"]+$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ContactIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    organization: str = Field(default="", max_length=160)
    subject: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=5000)
    website: str = Field(default="", max_length=200)  # honeypot: real visitors never see or fill it

    @field_validator("name", "email", "organization", "subject")
    @classmethod
    def _one_line(cls, v: str) -> str:
        if _CONTROL.search(v) or "\n" in v or "\r" in v:
            raise ValueError("must be a single line")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        if not _EMAIL_OK.match(v):
            raise ValueError("invalid email address")
        return v

    @field_validator("message")
    @classmethod
    def _message(cls, v: str) -> str:
        return _CONTROL.sub("", v)


@router.post("/contact", status_code=202, dependencies=[Depends(csrf_protect)])
def send_contact(body: ContactIn, request: Request) -> dict:
    cfg = get_config(request)
    rate_limit(get_factory(request), security.rl_key("ip", "contact", client_ip(request, cfg)), *cfg.rl_contact_ip)
    if body.website:
        return {"status": "sent"}  # a bot filled the hidden field: answer as if it worked, send nothing
    try:
        get_mailer(request).send_contact(
            get_settings().contact_to, body.name, body.email, body.organization, body.subject, body.message
        )
    except Exception as exc:  # noqa: BLE001 - class name only, never the visitor's text
        log.warning("contact mail failed (%s)", type(exc).__name__)
        raise HTTPException(502, "send_failed") from None
    return {"status": "sent"}
