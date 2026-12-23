"""Runs the Agent Swarm's offline voice service (Whisper on the CPU) on this app's own port, so both apps can
have a Speak button at the same time. Nothing in the swarm's folder is changed: its voice_server.py is
imported as it is and only told a different port.

    <voice venv python> voice_shim.py <folder holding voice_server.py> <port>
"""
import sys

sys.path.insert(0, sys.argv[1])
import voice_server  # noqa: E402   (loads the speech model; about a second)

voice_server.PORT = int(sys.argv[2])
sys.exit(voice_server.main())
