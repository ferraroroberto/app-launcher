"""The bearer the ``webapp_client`` fixture configures and sends.

A test that builds its own non-loopback ``TestClient`` on the fixture's app
sends ``AUTH``; a WebSocket passes ``FIXTURE_TOKEN`` as ``?token=``.
"""

FIXTURE_TOKEN = "fixture-token"
AUTH = {"Authorization": f"Bearer {FIXTURE_TOKEN}"}
