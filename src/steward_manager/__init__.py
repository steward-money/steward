"""Steward's manager (simple install 3a): the one container that holds the Docker socket. It serves its own screens on
127.0.0.1 behind a token, starts Steward from a signed release pinned by digest, and runs the machine check. It imports
nothing from steward, steward_gateway, steward_pdf or steward_boundary, and none of them imports it."""
