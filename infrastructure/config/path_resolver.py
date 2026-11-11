"""Path Resolver - Resolves global or CLAUDE_CONFIG_DIR-isolated paths."""

from pathlib import Path


class PathResolver:
    """Resolves Claude Code configuration, state, and plugin paths.

    Supports two layouts:
    1. Global layout (``PathResolver()`` or ``PathResolver(home_dir=...)``):
       ``claude_dir`` = ``<home>/.claude``, ``claude_json`` = ``<home>/.claude.json``.
    2. Direct ``CLAUDE_CONFIG_DIR`` layout (``PathResolver(config_dir=...)``):
       ``claude_dir`` = ``<config_dir>``, ``claude_json`` = ``<config_dir>/.claude.json``.
    """

    def __init__(self, home_dir: Path | None = None, *, config_dir: Path | None = None):
        self._config_dir = config_dir
        self._home = home_dir or Path.home()

    @classmethod
    def for_config_dir(cls, config_dir: Path) -> "PathResolver":
        """Create a resolver rooted directly at ``CLAUDE_CONFIG_DIR``."""
        return cls(config_dir=config_dir)

    @property
    def claude_dir(self) -> Path:
        """Directory holding ``settings.json``, ``plugins/``, and ``skills/``."""
        if self._config_dir is not None:
            return self._config_dir
        return self._home / ".claude"

    @property
    def settings_file(self) -> Path:
        """Path to ``settings.json``."""
        return self.claude_dir / "settings.json"

    @property
    def claude_json(self) -> Path:
        """Path to ``.claude.json``."""
        if self._config_dir is not None:
            return self._config_dir / ".claude.json"
        return self._home / ".claude.json"

    @property
    def plugins_dir(self) -> Path:
        """Path to ``plugins/`` directory."""
        return self.claude_dir / "plugins"

    @property
    def marketplaces_dir(self) -> Path:
        """Path to ``plugins/marketplaces`` directory."""
        return self.plugins_dir / "marketplaces"

    @property
    def known_marketplaces_file(self) -> Path:
        """Path to ``plugins/known_marketplaces.json``."""
        return self.plugins_dir / "known_marketplaces.json"


__all__ = ["PathResolver"]
