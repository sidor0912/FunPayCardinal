"""
Чтение ленты событий аккаунта (`GET /api/events/get`).
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import TYPE_CHECKING, Callable, Generator

from ..common import utils
from .events import BaseEvent

if TYPE_CHECKING:
    from ..account import Account

logger = logging.getLogger("FunPayAPI.feed")


class EventsFeed:
    """
    Состояние ленты событий: тег объекта `events` для runner/, курсор и постраничное чтение.

    Ленту не опрашивают по таймеру: чтение начинается, только когда runner/ вернул объект `events`
    (см. :meth:`on_runner_object`). Дальше :meth:`read` за один вызов читает одну страницу, поэтому паузы между
    страницами и повторами не блокируют получение остальных событий Runner'а.

    :param account: экземпляр аккаунта.
    :type account: :class:`FunPayAPI.account.Account`

    :param cursor_path: путь к JSON-файлу, в котором хранятся курсоры ({ID пользователя: курсор}).
    :type cursor_path: :obj:`str`

    :param on_page: генератор событий Runner'а по событиям страницы. Все нужные данные должен получить до первого
        yield: при исключении страница читается повторно.

    :param on_sync: генератор событий Runner'а для сверки (аргумент - устарел ли курсор). При исключении курсор
        не сохраняется.
    """
    ORDER_EVENT_TYPES = ("order.paid", "order.closed", "order.refunded", "order.partially_refunded",
                         "order.reopened")
    """Известные типы событий. События других типов пропускаются."""
    PAGE_DELAY = 2
    """Минимальная пауза (в секундах) перед запросом следующей страницы."""
    RETRY_DELAY_START = 5
    """Пауза (в секундах) после первой ошибки чтения, далее удваивается."""
    RETRY_DELAY_MAX = 300
    """Максимальная пауза (в секундах) после ошибки чтения."""

    def __init__(self, account: Account, cursor_path: str,
                 on_page: Callable[[list], Generator[BaseEvent, None, None]],
                 on_sync: Callable[[bool], Generator[BaseEvent, None, None]]):
        self.__on_page = on_page
        self.__on_sync = on_sync
        self.account: Account = account
        self.cursor_path: str = cursor_path
        self.__cursors: dict[str, str] = self.__load_cursors()
        self.__user_id: int | None = None
        self.__tag = ""
        self.__pending_tag: str | None = None
        """Тег из ответа runner/, запустившего текущее чтение (None - сейчас ничего не читаем)."""
        self.__errors = 0
        self.__next_request_time = 0.0

    @property
    def tag(self) -> str:
        """
        Тег объекта `events` для следующего запроса к runner/. Меняется только после чтения всех страниц.
        """
        self.__check_user()
        return self.__tag

    @property
    def is_healthy(self) -> bool:
        """
        False, если последнее чтение ленты завершилось ошибкой.
        """
        return not self.__errors

    def reset(self):
        """
        Сбрасывает тег и незаконченное чтение (курсор сохраняется).
        """
        self.__tag = ""
        self.__pending_tag = None
        self.__errors = 0
        self.__next_request_time = 0.0

    def __check_user(self):
        # после смены golden_key тег и незаконченное чтение относятся к другому аккаунту
        if self.__user_id != self.account.id:
            self.reset()
            self.__user_id = self.account.id

    def on_runner_object(self, obj: dict):
        """
        Обрабатывает объект `events` из ответа runner/ с `data: true`.
        """
        self.__check_user()
        # пока идет чтение, новые объекты не запускают второе и не перезаписывают тег текущего
        if str(obj.get("id")) == str(self.account.id) and obj.get("data") and self.__pending_tag is None:
            self.__pending_tag = obj.get("tag") or ""

    def __fail(self, error: Exception):
        delay = utils.backoff_delay(self.__errors, self.RETRY_DELAY_START, self.RETRY_DELAY_MAX)
        self.__errors += 1
        self.__next_request_time = time.monotonic() + delay
        logger.error(f"Не удалось обработать ленту событий. Повтор через {round(delay)} сек.")  # locale
        logger.debug(f"{error}", exc_info=True)

    def read(self) -> Generator[BaseEvent, None, None]:
        """
        Читает очередную страницу ленты, если есть что читать и пауза закончилась.

        Курсор сохраняется после того, как потребитель обработал все события страницы
        (запросил у генератора следующее значение после последнего из них).
        """
        self.__check_user()
        if self.__pending_tag is None or time.monotonic() < self.__next_request_time:
            return

        user_id = str(self.account.id)
        synced = False
        while True:
            cursor = self.__cursors.get(user_id)
            try:
                page = self.account.get_events(cursor)
            except Exception as e:
                self.__fail(e)
                return

            if cursor is not None and not page.cursor_expired:
                break
            if synced:
                # курсор снова недействителен сразу после сверки - не зацикливаемся
                self.__next_request_time = time.monotonic() + self.RETRY_DELAY_START
                return
            # первый запуск или курсор устарел: потребитель сверяет заказы (лента в это время не читается),
            # затем сохраняем курсор и сразу забираем события, пришедшие за время сверки
            try:
                yield from self.__on_sync(page.cursor_expired)
            except Exception as e:
                self.__fail(e)
                return
            self.__save_cursor(user_id, page.next_cursor)
            synced = True

        events = [i for i in page.events if i.type in self.ORDER_EVENT_TYPES and i.order_id]
        try:
            yield from self.__on_page(events)
        except Exception as e:
            self.__fail(e)
            return
        self.__errors = 0
        self.__save_cursor(user_id, page.next_cursor)

        if page.has_more:
            self.__next_request_time = time.monotonic() + self.PAGE_DELAY
        else:
            self.__tag, self.__pending_tag = self.__pending_tag, None

    def __load_cursors(self) -> dict[str, str]:
        if not os.path.exists(self.cursor_path):
            return {}
        try:
            with open(self.cursor_path, "r", encoding="utf-8") as f:
                return dict(json.load(f))
        except (OSError, ValueError, TypeError):
            logger.warning(f"Не удалось прочитать курсоры ленты событий из {self.cursor_path}.")  # locale
            logger.debug("TRACEBACK", exc_info=True)
            return {}

    def __save_cursor(self, user_id: str, cursor: str):
        if self.__cursors.get(user_id) == cursor:
            return
        self.__cursors[user_id] = cursor
        try:
            os.makedirs(os.path.dirname(self.cursor_path) or ".", exist_ok=True)
            temp_path = f"{self.cursor_path}.tmp"
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(self.__cursors, f)
            os.replace(temp_path, self.cursor_path)  # не оставляем обрезанный файл при падении во время записи
        except OSError:
            logger.error(f"Не удалось сохранить курсор ленты событий в {self.cursor_path}.")  # locale
            logger.debug("TRACEBACK", exc_info=True)
