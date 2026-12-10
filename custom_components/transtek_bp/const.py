"""
Constants for the Transtek-based blood pressure monitor integration (Zewa, Hello Heart, ...).

Business/Process Intent:
    Shared identifiers. Model-specific values (manufacturer, model name,
    UUIDs) now live in profiles/, not here.

Technical Notes:
    DOMAIN must match the folder name under custom_components/ exactly.
    CONF_PROFILE is the config-entry key naming the DeviceProfile in use.
"""

DOMAIN = "transtek_bp"
CONF_PROFILE = "profile"
