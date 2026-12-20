"""Registry for installed language plugins."""

from __future__ import annotations

from app.plugins.base import LanguagePlugin
from app.plugins.english import EnglishPlugin
from app.plugins.german import GermanPlugin


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, LanguagePlugin] = {}
        self.register(EnglishPlugin())
        self.register(GermanPlugin())

    def register(self, plugin: LanguagePlugin) -> None:
        self._plugins[plugin.code] = plugin

    def get(self, lang_code: str) -> LanguagePlugin:
        if lang_code not in self._plugins:
            raise KeyError(f"Unsupported language plugin: {lang_code}")
        return self._plugins[lang_code]

    def list_plugins(self) -> list[dict[str, object]]:
        return [
            {
                "code": p.code,
                "display_name": p.display_name,
                "native_label": p.native_label or p.display_name,
                "special_chars": p.special_chars,
                "supports_ascii_grading": p.supports_ascii_grading,
            }
            for p in self._plugins.values()
        ]

    def has(self, lang_code: str) -> bool:
        return lang_code in self._plugins

    def default_code(self) -> str:
        if "en" in self._plugins:
            return "en"
        return next(iter(self._plugins.keys()))


registry = PluginRegistry()
