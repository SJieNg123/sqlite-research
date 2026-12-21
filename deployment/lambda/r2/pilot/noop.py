"""Timing-pilot handler: does nothing. It returns whether this is its environment's first
invocation and the point id it was configured with; it reads no file and times nothing."""
import os

_FIRST = [True]


def handler(event, context):
    fresh, _FIRST[0] = _FIRST[0], False
    return {"fresh_environment": fresh, "point_env": os.environ.get("PILOT_POINT"),
            "point_request": (event or {}).get("point_id")}
