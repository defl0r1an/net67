"""Qt может показать виджет до того, как его конструктор создаст таймеры."""


def is_built(widget, field: str) -> bool:
    return field in widget.__dict__


__all__ = ["is_built"]
