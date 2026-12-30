"""Qt хранит указатель на стиль даже после удаления обёртки Python. Поэтому стилями меню и полей владеет приложение."""

from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QStyle, QStyleFactory

_kept: dict[str, QStyle] = {}


class KeptStyleFactory:
    @staticmethod
    def create(name: str) -> QStyle | None:
        style = _kept.get(name)
        if style is None or sip.isdeleted(style):
            style = QStyleFactory.create(name)
            if style is None:
                return None
            style.setParent(QApplication.instance())
            _kept[name] = style
        return style

    keys = staticmethod(QStyleFactory.keys)


def keep_library_styles() -> None:
    from qfluentwidgets.common import style_sheet
    from qfluentwidgets.components.widgets import menu

    for module in (style_sheet, menu):
        module.QStyleFactory = KeptStyleFactory


__all__ = ["KeptStyleFactory", "keep_library_styles"]
