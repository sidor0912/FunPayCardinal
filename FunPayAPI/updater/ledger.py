"""
Учет обработанных заказов.
"""
from __future__ import annotations

import json
import logging
import os

from ..common.enums import OrderStatuses

logger = logging.getLogger("FunPayAPI.ledger")


class OrderLedger:
    """
    Последние статусы и события ленты заказов, о которых Runner уже сообщил. Хранится на диске, чтобы повторное
    событие ленты (в т.ч. после перезапуска) не привело к повторной реакции.

    :param path: путь к JSON-файлу.
    :type path: :obj:`str`
    """
    MAX_SIZE = 5000
    """Сколько последних заказов хранить."""

    def __init__(self, path: str):
        self.path: str = path
        self.__orders: dict[str, list] = {}
        """{ID заказа: [статус или None, тип последнего события ленты или None]}"""
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    # int - прежний формат (только статус)
                    self.__orders = {k: v if isinstance(v, list) else [v, None] for k, v in dict(json.load(f)).items()}
            except (OSError, ValueError, TypeError):
                logger.warning(f"Не удалось прочитать обработанные заказы из {path}.")  # locale
                logger.debug("TRACEBACK", exc_info=True)

    def get(self, order_id: str) -> OrderStatuses | None:
        status = self.__orders.get(order_id, (None, None))[0]
        return None if status is None else OrderStatuses(status)

    def get_event(self, order_id: str) -> str | None:
        """
        Тип последнего события ленты по заказу.
        """
        return self.__orders.get(order_id, (None, None))[1]

    def update(self, statuses: dict[str, OrderStatuses]):
        """
        Запоминает статусы заказов и сохраняет файл, если что-то изменилось.
        """
        self.__set({order_id: status.value for order_id, status in statuses.items()}, 0)

    def set_event(self, order_id: str, event_type: str):
        """
        Запоминает тип последнего события ленты по заказу.
        """
        self.__set({order_id: event_type}, 1)

    def __set(self, values: dict, index: int):
        changed = False
        for order_id, value in values.items():
            record = self.__orders.get(order_id, [None, None])
            if record[index] != value:
                self.__orders.pop(order_id, None)  # недавно измененные - в конец, они вытесняются последними
                record[index] = value
                self.__orders[order_id] = record
                changed = True
        if not changed:
            return
        for order_id in list(self.__orders)[:-self.MAX_SIZE]:
            del self.__orders[order_id]
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(f"{self.path}.tmp", "w", encoding="utf-8") as f:
                json.dump(self.__orders, f)
            os.replace(f"{self.path}.tmp", self.path)
        except OSError:
            logger.error(f"Не удалось сохранить обработанные заказы в {self.path}.")  # locale
            logger.debug("TRACEBACK", exc_info=True)
