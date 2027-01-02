"""Decision and tool-search routing for Claude Code, Codex and Antigravity."""

import os

# providers.py and inputs.py live in the skill folder, because that folder is installed on its own.
# There is one copy of each; the modules here find them through the package path.
__path__.append(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "plugins",
                             "decision-router", "skills", "label-many", "scripts", "decision_router"))
