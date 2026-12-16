"""Read and update the signed-in user's settings."""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import preferences as svc
from nova_api.services.dependencies import current_user
from nova_api.services.notifications import notify

router = APIRouter()


class PreferenceUpdate(BaseModel):
    values: dict


def _save(db: Session, user: User, before: dict, updated: dict,
          event: str, details: dict) -> dict:
    """Audit a settings save and notify (as before, on every save)."""
    changed = svc.preference_diff(before, updated)
    db.add(AuditEvent(user_id=user.id, event_type=event,
                      details={**details, "changed": sorted(changed)}))
    if updated.get("notifications_enabled"):
        notify(db, user.id, "Settings updated",
               "Your NOVA preferences were saved.", kind="system")
    db.commit()
    return {"preferences": updated, "changed": changed}


@router.get("/preferences")
def read_preferences(user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    return {"preferences": svc.get_preferences(db, user)}


@router.get("/preferences/schema")
def read_preference_schema(user: User = Depends(current_user)):
    return {"schema": svc.preference_schema()}


@router.get("/preferences/presets")
def read_presets(user: User = Depends(current_user)):
    return {"presets": svc.list_presets()}


@router.post("/preferences/preset/{name}")
def apply_preset(name: str, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    before = svc.get_preferences(db, user)
    try:
        updated = svc.apply_preset(db, user, name)
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _save(db, user, before, updated, "preferences.preset",
                 {"preset": name})


@router.get("/preferences/export")
def export_preferences(user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    return svc.export_profile(db, user)


@router.post("/preferences/import")
def import_preferences(payload: dict, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    before = svc.get_preferences(db, user)
    try:
        updated = svc.import_profile(db, user, payload)
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _save(db, user, before, updated, "preferences.imported", {})


@router.post("/preferences/reset")
def reset_preferences(user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    before = svc.get_preferences(db, user)
    updated = svc.reset_preferences(db, user)
    return _save(db, user, before, updated, "preferences.reset", {})


@router.put("/preferences")
def write_preferences(payload: PreferenceUpdate,
                      user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    if not payload.values:
        raise HTTPException(status_code=422,
                            detail="values must not be empty")
    before = svc.get_preferences(db, user)
    try:
        updated = svc.update_preferences(db, user, payload.values)
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _save(db, user, before, updated, "preferences.updated",
                 {"keys": sorted(payload.values)})


class PreferenceValueUpdate(BaseModel):
    value: object


class PreferencePreviewRequest(BaseModel):
    values: dict = {}


def _preview(current: dict, changes: dict) -> dict:
    """What an update would do, without saving anything."""
    clean = svc.validate(changes)
    merged = {**current, **clean}
    return {
        "valid": True,
        "changed": svc.preference_diff(current, merged),
        "resulting_preferences": merged,
        "analytics": svc.preference_analytics(merged),
        "suggested_preset": svc.suggest_preset(merged)["suggested"],
    }


@router.get("/preferences/analytics")
def read_preference_analytics(user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    """Customisation level, grouped settings and notification state."""
    values = svc.get_preferences(db, user)
    return {"analytics": svc.preference_analytics(values),
            "preferences": values}


@router.get("/preferences/locale")
def read_locale_bundle(user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    """Effective direction, separators and calendar facts."""
    return {"locale": svc.locale_bundle(svc.get_preferences(db, user))}


@router.get("/preferences/timezone")
def read_timezone_info(zone: str | None = Query(default=None,
                                                max_length=64),
                       at: str | None = Query(default=None, max_length=64),
                       user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    """Offset/DST/local time for a zone (default: the user's own)."""
    name = zone or svc.get_preferences(db, user)["timezone"]
    moment = None
    if at:
        try:
            moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail="at must be an ISO 8601 datetime") from exc
    try:
        return {"timezone": svc.timezone_info(name, at=moment)}
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/preferences/changed")
def read_changed_preferences(user: User = Depends(current_user),
                             db: Session = Depends(get_db)):
    """Only the settings that differ from their defaults."""
    values = svc.get_preferences(db, user)
    changed = svc.preference_diff(svc.DEFAULTS, values)
    return {"changed": changed, "count": len(changed),
            "total_settings": len(svc.DEFAULTS),
            "customisation_percent": round(
                len(changed) * 100 / len(svc.DEFAULTS), 2)}


@router.post("/preferences/preview")
def preview_preferences(payload: PreferencePreviewRequest,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Validate and diff a change without saving it."""
    if not payload.values:
        raise HTTPException(status_code=422,
                            detail="values must not be empty")
    try:
        return _preview(svc.get_preferences(db, user), payload.values)
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/preferences/suggest-preset")
def suggest_preset(payload: PreferencePreviewRequest,
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Rank presets against current settings (or supplied values)."""
    current = svc.get_preferences(db, user)
    if payload.values:
        try:
            current = {**current, **svc.validate(payload.values)}
        except svc.PreferenceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return svc.suggest_preset(current)


@router.post("/preferences/locale-defaults")
def apply_locale_defaults(user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    """Set date format / week start to the language's conventions."""
    before = svc.get_preferences(db, user)
    language_defaults = svc._LOCALES[before["language"]]
    changes = {"date_format": language_defaults["date_format"],
               "first_day_of_week": language_defaults["first_day_of_week"]}
    updated = svc.update_preferences(db, user, changes)
    return _save(db, user, before, updated,
                 "preferences.locale_defaults",
                 {"language": before["language"]})


@router.put("/preferences/{key}")
def write_one_preference(key: str, payload: PreferenceValueUpdate,
                         user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Update a single setting, audited like a full save."""
    if key not in svc.DEFAULTS:
        raise HTTPException(status_code=404, detail="Unknown setting.")
    before = svc.get_preferences(db, user)
    try:
        updated = svc.update_preferences(db, user, {key: payload.value})
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result = _save(db, user, before, updated, "preferences.updated",
                   {"keys": [key]})
    return {"key": key, "value": updated[key],
            "schema": svc.preference_schema()[key], **result}


@router.delete("/preferences/{key}")
def reset_one_preference(key: str, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Restore one setting to its default, leaving the rest alone."""
    if key not in svc.DEFAULTS:
        raise HTTPException(status_code=404, detail="Unknown setting.")
    before = svc.get_preferences(db, user)
    updated = svc.update_preferences(db, user, {key: svc.DEFAULTS[key]})
    result = _save(db, user, before, updated, "preferences.reset_one",
                   {"keys": [key]})
    return {"key": key, "value": updated[key],
            "default": svc.DEFAULTS[key], **result}


def _validate_each(values: dict) -> dict:
    """Per-key validation results instead of failing on the first."""
    results = {}
    for key, value in values.items():
        try:
            clean = svc.validate({key: value})
            results[key] = {"valid": True, "value": clean[key]}
        except svc.PreferenceError as exc:
            results[key] = {"valid": False, "error": str(exc)}
    valid = sum(1 for entry in results.values() if entry["valid"])
    return {"results": results, "valid_count": valid,
            "invalid_count": len(results) - valid,
            "all_valid": valid == len(results) and bool(results)}


@router.post("/preferences/validate")
def validate_preferences(payload: PreferencePreviewRequest,
                         user: User = Depends(current_user)):
    """Check each proposed setting separately; saves nothing."""
    if not payload.values:
        raise HTTPException(status_code=422,
                            detail="values must not be empty")
    return _validate_each(payload.values)


@router.get("/preferences/groups")
def read_preference_groups(user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    """Settings grouped for a UI, with schema and current values."""
    values = svc.get_preferences(db, user)
    schema = svc.preference_schema()
    analytics = svc.preference_analytics(values)
    groups = {}
    for group, entry in analytics["groups"].items():
        groups[group] = {
            "settings": [{"key": key, "value": values[key],
                          "default": svc.DEFAULTS[key],
                          "changed": values[key] != svc.DEFAULTS[key],
                          "schema": schema[key]}
                         for key in entry["settings"]],
            "changed_from_default": entry["changed_from_default"],
        }
    return {"groups": groups, "count": len(groups)}


@router.get("/preferences/presets/{name}")
def read_preset_detail(name: str, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    """One preset plus what applying it would change right now."""
    presets = svc.list_presets()
    if name not in presets:
        raise HTTPException(status_code=404,
                            detail=f"unknown preset: {name}")
    current = svc.get_preferences(db, user)
    merged = {**current, **presets[name]}
    return {"preset": name, "values": presets[name],
            "would_change": svc.preference_diff(current, merged),
            "already_matching": [key for key, value in presets[name].items()
                                 if current.get(key) == value]}


@router.post("/preferences/import/preview")
def preview_import_profile(payload: dict,
                           user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    """Preview importing a profile without applying it."""
    if payload.get("profile_version") not in (None, svc.PROFILE_VERSION):
        raise HTTPException(status_code=422,
                            detail="unsupported profile_version")
    values = payload.get("preferences", payload)
    if not isinstance(values, dict) or not values:
        raise HTTPException(status_code=422,
                            detail="profile contains no preferences")
    validation = _validate_each(values)
    if not validation["all_valid"]:
        return {"valid": False, "validation": validation}
    try:
        preview = _preview(svc.get_preferences(db, user), values)
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"valid": True, "validation": validation, **preview}


@router.get("/preferences/export/download")
def download_preferences(user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """The portable profile as a downloadable JSON file."""
    profile = svc.export_profile(db, user)
    db.add(AuditEvent(user_id=user.id,
                      event_type="preferences.exported", details={}))
    db.commit()
    return Response(
        content=json.dumps(profile, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition":
                 'attachment; filename="nova-preferences.json"'})



class PreferenceGroupReset(BaseModel):
    group: str


@router.post("/preferences/reset-group")
def reset_preference_group(payload: PreferenceGroupReset,
                           user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    """Restore one settings group to defaults, leaving the rest."""
    groups = svc._SETTING_GROUPS
    if payload.group not in groups:
        raise HTTPException(
            status_code=422,
            detail=f"group must be one of: {', '.join(sorted(groups))}")
    before = svc.get_preferences(db, user)
    changes = {key: svc.DEFAULTS[key] for key in groups[payload.group]}
    updated = svc.update_preferences(db, user, changes)
    result = _save(db, user, before, updated,
                   "preferences.reset_group", {"group": payload.group})
    return {"group": payload.group, "reset_keys": sorted(changes),
            **result}


@router.get("/preferences/{key}")
def read_one_preference(key: str, user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """One setting with its schema entry; unknown keys are a 404."""
    if key not in svc.DEFAULTS:
        raise HTTPException(status_code=404, detail="Unknown setting.")
    values = svc.get_preferences(db, user)
    return {"key": key, "value": values[key],
            "schema": svc.preference_schema()[key]}
