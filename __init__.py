"""basalt-endpoint: lazily starts the Basalt engine
on the first request for the configured model, with a VRAM guard, idle
auto-stop, crash recovery and orphan adoption."""

from .basalt_endpoint import register  # noqa: F401
