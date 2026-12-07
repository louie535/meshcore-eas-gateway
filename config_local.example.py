"""Copy to config_local.py and edit locally. Never commit the populated file."""
from pathlib import Path
WEATHER_API_KEY = ""
LOCATION = ""
MESHCORE_CLI = Path.home() / ".local/bin/meshcli"
MESHCORE_PORT = ""
CHANNEL = 1
CHANNEL_NAME = ""  # exact name configured on both radios
NWS_STATES = ()  # e.g. ("CA",)
AREAS = {}  # map NWS UGC county/zone codes to readable labels
SAME_STATE_CODES = {}  # map two-digit FIPS state codes to postal abbreviations
TIMEZONE = "UTC"
NWS_USER_AGENT = ""  # identify your application and contact
