"""Versioned sandbox API response contracts and normalization."""
from __future__ import annotations
import json, os
from pathlib import Path
from typing import Any
DEFAULT_SCHEMA = Path(__file__).with_name("response_schemas") / "place_by_budget_v1.json"
class SchemaValidationError(ValueError):
    def __init__(self, message: str, *, errors=None, schema_version=None):
        super().__init__(message); self.errors=list(errors or [message]); self.schema_version=schema_version or "unknown"
def _path_value(document: Any, path: str):
    value=document
    for part in path.split("."):
        if isinstance(value,list):
            try: value=value[int(part)]
            except (ValueError,IndexError): return None
        elif isinstance(value,dict):
            if part not in value: return None
            value=value[part]
        else: return None
    return value
def _matches_type(value: Any, expected: str) -> bool:
    if expected=="object": return isinstance(value,dict)
    if expected=="array": return isinstance(value,list)
    if expected=="string": return isinstance(value,str) and bool(value.strip())
    if expected=="integer": return isinstance(value,int) and not isinstance(value,bool)
    if expected=="number": return isinstance(value,(int,float)) and not isinstance(value,bool)
    if expected=="boolean": return isinstance(value,bool)
    return False
def _load_schema(path,message):
    try: schema=json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError,ValueError) as exc:
        raise SchemaValidationError(f"{message}: {exc}",errors=[f"schema_load_error: {exc}"]) from exc
    if not isinstance(schema,dict) or not schema.get("schema_version"): raise SchemaValidationError(message)
    return schema
def load_response_schema(schema_path=None):
    configured=schema_path or os.getenv("SANDBOX_PLACE_RESPONSE_SCHEMA")
    return _load_schema(configured or DEFAULT_SCHEMA,"Unable to load active sandbox response schema")
def validate_response(body: Any,schema: dict):
    errors=[]
    if not isinstance(body,dict):
        raise SchemaValidationError("Sandbox response must be a JSON object.",errors=["$ must be an object"],schema_version=schema.get("schema_version"))
    for rule in schema.get("required_paths",[]):
        path=rule["path"]; value=_path_value(body,path)
        if value is None and rule.get("required",True): errors.append(f"{path}: required field is missing or null"); continue
        if value is None: continue
        expected=rule.get("type")
        if expected and not _matches_type(value,expected): errors.append(f"{path}: expected {expected}, got {type(value).__name__}"); continue
        if "allowed_values" in rule and value not in rule["allowed_values"]: errors.append(f"{path}: unsupported value {value!r}")
        if "min_items" in rule and len(value)<rule["min_items"]: errors.append(f"{path}: expected at least {rule['min_items']} item(s)")
        if "max_items" in rule and len(value)>rule["max_items"]: errors.append(f"{path}: expected at most {rule['max_items']} item(s)")
        if "minimum" in rule and value<rule["minimum"]: errors.append(f"{path}: value must be >= {rule['minimum']}")
    if errors: raise SchemaValidationError("Sandbox response does not match the active schema.",errors=errors,schema_version=schema.get("schema_version"))
def validate_error_response(body: Any,schema_path=None):
    configured=schema_path or os.getenv("SANDBOX_PLACE_ERROR_RESPONSE_SCHEMA")
    default=Path(__file__).with_name("response_schemas")/"place_by_budget_error_v1.json"
    validate_response(body,_load_schema(configured or default,"Unable to load active sandbox error schema"))
def normalize_place_by_budget_response(body: dict,schema_path=None) -> dict:
    schema=load_response_schema(schema_path); validate_response(body,schema); paths=schema["field_paths"]
    def get(name,default=None):
        value=_path_value(body,paths[name]); return default if value is None else value
    order_ids=[str(v).strip() for v in get("order_ids",[]) if str(v).strip()]
    details=get("order_details",[]); detail=details[0] if details and isinstance(details[0],dict) else {}
    filled=float(get("filled_quantity",0)); average=float(get("average_price",0))
    execution_status=str(get("execution_status")).strip().upper()
    if execution_status not in set(schema.get("known_execution_statuses",[])):
        raise SchemaValidationError(f"Unsupported execution status: {execution_status}",
            errors=[f"{paths['execution_status']}: unsupported value {execution_status!r}"],schema_version=schema.get("schema_version"))
    nested_execution_status=str(get("nested_execution_status")).strip().upper()
    if nested_execution_status != execution_status:
        raise SchemaValidationError("Placement and nested order execution statuses disagree.",
            errors=[f"Nested order execution status {nested_execution_status!r} does not match placement status {execution_status!r}"],
            schema_version=schema.get("schema_version"))
    position_open=filled>0 and execution_status in set(schema.get("position_execution_statuses",[]))
    return {"schema_version":schema["schema_version"],"api_status":get("api_status"),"mode":get("mode"),
        "successful_orders":get("successful_orders"),"failed_orders":get("failed_orders"),
        "placement_result_status":get("placement_result_status"),
        "placement_status":str(get("placement_status")).strip().upper(),"execution_status":execution_status,
        "order_ids":order_ids,"order_id":order_ids[0] if len(order_ids)==1 else None,
        "order_details":details,"filled_quantity":filled,"average_price":average,
        "rejection_reason":get("rejection_reason"),"position_open":position_open,
        "instrument_key":get("instrument_key"),"trading_symbol":get("trading_symbol") or detail.get("trading_symbol"),
        "quantity":get("quantity") if get("quantity") is not None else detail.get("quantity")}
