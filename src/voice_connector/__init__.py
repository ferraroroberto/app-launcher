"""The voice connector's logic: its config block, the Cloudflare Access token
check, the tool replies and the call log.

The listener that serves these lives in ``app/webapp/voice_connector/``. Nothing
here imports the webapp or calls a launcher route (docs/interaction/voice-connector.md).
"""
