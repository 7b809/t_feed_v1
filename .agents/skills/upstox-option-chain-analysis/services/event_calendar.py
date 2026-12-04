"""Normalized, source-attributed market event ingestion."""
from __future__ import annotations
from datetime import datetime, timezone
from hashlib import sha256
import re
from typing import Any
from urllib.parse import urlparse

def _timestamp(value: Any, field: str, required: bool = True) -> str | None:
    if value in (None, "") and not required: return None
    if not isinstance(value, str) or not value.strip(): raise ValueError(f"{field} is required")
    try: parsed=datetime.fromisoformat(value.strip().replace("Z","+00:00"))
    except ValueError as exc: raise ValueError(f"{field} must be ISO-8601") from exc
    if parsed.tzinfo is None: raise ValueError(f"{field} must include a timezone offset")
    return parsed.astimezone(timezone.utc).isoformat()

def normalize_event(raw: dict[str, Any], *, feed_url: str, captured_at: str | None = None) -> dict[str, Any]:
    if not isinstance(raw,dict): raise ValueError("event must be an object")
    title=raw.get("title") or raw.get("heading")
    url=raw.get("source_url") or raw.get("url") or raw.get("article_link")
    if not isinstance(title,str) or not title.strip(): raise ValueError("title is required")
    if not isinstance(url,str) or urlparse(url).scheme not in {"https","http"}: raise ValueError("source_url must be HTTP(S)")
    kind=str(raw.get("event_type") or "scheduled").lower()
    if kind not in {"scheduled","breaking_news"}: raise ValueError("unsupported event_type")
    scheduled=_timestamp(raw.get("scheduled_at"),"scheduled_at",kind=="scheduled")
    published=_timestamp(raw.get("published_at"),"published_at",False)
    source_time=_timestamp(raw.get("source_timestamp") or published,"source_timestamp")
    if kind=="breaking_news" and published is None: published=source_time
    status=str(raw.get("status") or ("scheduled" if kind=="scheduled" else "published")).lower()
    if status not in {"scheduled","occurred","cancelled","postponed","unknown","published","updated","retracted"}: raise ValueError("unsupported status")
    verify=raw.get("verification_state","source_attributed")
    if verify not in {"source_attributed","independently_verified","unverified"}: raise ValueError("unsupported verification_state")
    identity_time=scheduled or published
    if identity_time:
        dt=datetime.fromisoformat(identity_time)
        identity_time=dt.astimezone(timezone.utc).isoformat() if kind=="scheduled" else dt.astimezone(timezone.utc).date().isoformat()
    else: identity_time=url.casefold().rstrip("/")
    normalized=re.sub(r"[^a-z0-9]+"," ",title.casefold()).strip()
    event_id=sha256(f"{kind}|{normalized}|{identity_time}".encode()).hexdigest()
    return {"event_id":event_id,"dedupe_key":event_id,"event_type":kind,"title":title.strip(),
      "summary":raw.get("summary"),"category":str(raw.get("category") or "unspecified").upper(),
      "country":raw.get("country"),"source_name":str(raw.get("source_name") or raw.get("provider") or "configured_feed"),
      "affected_indices":raw.get("affected_indices",[]),"affected_instruments":raw.get("affected_instruments",[]),
      "scheduled_at":scheduled,"published_at":published,"source_timestamp":source_time,
      "source_url":url,"feed_url":feed_url,"source_status":str(raw.get("source_status") or "published"),
      "verification_state":verify,"status":status,"importance":raw.get("importance","unspecified"),
      "actual":raw.get("actual"),"forecast":raw.get("forecast"),"previous":raw.get("previous"),
      "revised_previous":raw.get("revised_previous"),"expected_impact":raw.get("expected_impact","undetermined"),
      "captured_at":captured_at or datetime.now(timezone.utc).isoformat()}

def extract_events(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload,list): return payload
    if isinstance(payload,dict) and isinstance(payload.get("events"),list): return payload["events"]
    raise ValueError('feed JSON must be a list or contain "events"')

def ingest_feed_payload(payload: Any, *, feed_url: str, collection: Any) -> dict[str,int]:
    inserted=duplicates=rejected=0
    for raw in extract_events(payload):
        try: event=normalize_event(raw,feed_url=feed_url)
        except (TypeError,ValueError): rejected+=1; continue
        try: collection.insert_one(event); inserted+=1
        except Exception as exc:
            if getattr(exc,"code",None)==11000 or "duplicate" in str(exc).lower(): duplicates+=1
            else: raise
    return {"inserted":inserted,"duplicates":duplicates,"rejected":rejected}

def ensure_event_indexes(collection: Any) -> None:
    collection.create_index("event_id",unique=True,name="uniq_event_id")
    collection.create_index([("scheduled_at",1),("category",1)],name="event_schedule_category")
    collection.create_index([("published_at",-1),("event_type",1)],name="event_published_type")
    collection.create_index([("affected_instruments",1),("published_at",-1)],name="event_instrument_published")
