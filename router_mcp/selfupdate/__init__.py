"""Updating the installation from the console (SPEC, «Update from the console (53)»).

`runner` is the separate process that does the work; `service` is what the web
process keeps: it writes requests, reads the runner's state and never touches
the checkout itself.
"""
