"""Offline build profiles, independent of online fast/standard/deep profiles."""
import os


def options(environ=None):
    environ = os.environ if environ is None else environ
    profile = environ.get("WORKBENCH_BUILD_PROFILE", "reference_full")
    if profile not in {"reference_full", "budgeted_index"}:
        raise ValueError("unsupported_build_profile")
    budgeted = profile == "budgeted_index"
    cache = environ.get("WORKBENCH_BUILD_CACHE", str(budgeted)).lower()
    reports = environ.get("WORKBENCH_COMMUNITY_REPORTS", "off" if budgeted else "on")
    if cache not in {"true", "false"} or reports not in {"on", "off"}:
        raise ValueError("invalid_build_options")
    if budgeted and environ.get("WORKBENCH_SPECIALIZED", "false").lower() != "true":
        raise ValueError("budgeted_build_requires_specialized")
    # Unified extraction uses the ID-based specialized graph exclusively.
    if budgeted and reports != "off":
        raise ValueError("unified_build_community_reports_not_supported")
    return {"version": "indexing-v1", "profile": profile, "cache": cache == "true",
            "extraction": "unified" if budgeted else "legacy_dual",
            "community_reports": reports}
