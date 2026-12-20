"""MCP client forms. Validate each answer against exactly the schema shown."""
from . import authority
from .errors import BridgeError
from .schema import validate
from .tools import obj


def legacy_review_schema(schema):
    """Adapt a redacted form to MCP 2025-06-18, or return None if it cannot be represented."""
    text = {"type": "string"}
    strings = {"type": "array", "items": text}
    labels = {"title": text, "description": text}
    integer = {"type": "integer"}
    length = {**integer, "minimum": 0}
    fields = {}
    try:
        validate(schema, obj({"type": {"const": "object"}, "properties": {"type": "object"},
                              "required": strings, **labels}, ("type", "properties")))
        if any(key not in schema["properties"] for key in schema.get("required", [])):
            return None
        for name, prop in schema["properties"].items():
            if not isinstance(prop, dict):
                return None
            field = dict(prop)
            kind = field.get("type")
            if kind == "string" and "oneOf" in field:
                if "enum" in field or "enumNames" in field:
                    return None
                options = field.pop("oneOf")
                option = obj({"const": text, "title": text}, ("const", "title"))
                validate(options, {"type": "array", "minItems": 1, "items": option})
                values = [o["const"] for o in options]
                if len(set(values)) != len(values):  # Repeated constants do not match exactly one branch.
                    return None
                field.update(enum=values, enumNames=[o["title"] for o in options])
            if kind == "string" and "enum" in field:
                keywords = {"enum": strings, "enumNames": strings}
            elif kind == "string":
                keywords = {"minLength": length, "maxLength": length,
                            "format": {"enum": ["date", "date-time", "email", "uri"]}}
            elif kind in ("number", "integer"):
                keywords = {"minimum": integer, "maximum": integer}
            elif kind == "boolean":
                keywords = {"default": {"type": "boolean"}}
            else:
                return None
            if kind != "boolean":
                field.pop("default", None)
            for bound in ("minLength", "maxLength", "minimum", "maximum"):
                value = field.get(bound)
                if isinstance(value, float) and value.is_integer():
                    field[bound] = int(value)
            validate(field, obj({"type": text, **labels, **keywords}, ("type",)))
            if "enumNames" in field and len(field["enumNames"]) != len(field["enum"]):
                return None
            fields[name] = field
    except BridgeError:
        return None
    adapted = {"type": "object", "properties": fields}
    if "required" in schema:
        adapted["required"] = schema["required"]
    return adapted


def client_form(req, version, capabilities):
    elic = capabilities.get("elicitation")
    if version < "2025-06-18" or not isinstance(elic, dict) or (elic and not isinstance(elic.get("form"), dict)):
        return None
    form = authority.review_form(req)
    if version < "2025-11-25":
        schema = legacy_review_schema(form["requestedSchema"])
        if schema is None:
            return None
        form["requestedSchema"] = schema
        form.pop("mode")
    return form


def client_answer(reply, form, kind):
    value = reply.get("result")
    if "error" in reply or not isinstance(value, dict) or value.get("action") not in ("accept", "decline", "cancel"):
        raise BridgeError("invalid_response", "Invalid response to the client review form")
    if value["action"] != "accept":
        return None
    content = value.get("content")
    validate(content, {**form["requestedSchema"], "additionalProperties": False}, code="invalid_response")
    return content if kind == "permission" else {"content": content}
