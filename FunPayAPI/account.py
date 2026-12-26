from __future__ import annotations

import html
from collections import OrderedDict
from typing import TYPE_CHECKING, Literal, Any, Optional, IO, Callable

import FunPayAPI.common.enums
from FunPayAPI.common.utils import parse_currency, RegularExpressions, strip_invisible_suffix
from .types import PaymentMethod, CalcResult

if TYPE_CHECKING:
    from .updater.runner import Runner

from requests_toolbelt import MultipartEncoder
from bs4 import BeautifulSoup
from datetime import datetime, timedelta, timezone
import requests
import logging
import random
import string
import json
import math
import threading
import time
import re

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib.parse import quote, urlparse
from . import types
from .common import exceptions, utils, enums

logger = logging.getLogger("FunPayAPI.account")
PRIVATE_CHAT_ID_RE = re.compile(r"users-\d+-\d+$")


class _FunPayRetry(Retry):
    """
    Стратегия автоповторов urllib3 для запросов к FunPay:

    * пауза уже перед первым повтором (5 сек., далее удвоение до 5 мин. со случайным разбросом);
    * POST не повторяется при тайм-ауте чтения (запрос мог быть обработан сервером).
    """
    BACKOFF_START = 5
    BACKOFF_MAX = 300

    def get_backoff_time(self):
        consecutive_errors = 0
        for record in reversed(self.history):
            if record.redirect_location is not None:
                break
            consecutive_errors += 1
        if not consecutive_errors:
            return 0
        return utils.backoff_delay(consecutive_errors - 1, self.BACKOFF_START, self.BACKOFF_MAX)

    def increment(self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None):
        if error is not None and method and method.upper() == "POST" and self._is_read_error(error):
            raise error.with_traceback(_stacktrace)
        return super().increment(method=method, url=url, response=response, error=error, _pool=_pool,
                                 _stacktrace=_stacktrace)


class Account:
    """
    Класс для управления аккаунтом FunPay.

    :param golden_key: токен (golden_key) аккаунта.
    :type golden_key: :obj:`str`

    :param user_agent: user-agent браузера, с которого был произведен вход в аккаунт.
    :type user_agent: :obj:`str`

    :param requests_timeout: тайм-аут ожидания ответа на запросы.
    :type requests_timeout: :obj:`int` or :obj:`float`

    :param proxy: прокси для запросов.
    :type proxy: :obj:`dict` {:obj:`str`: :obj:`str` or :obj:`None`

    :param locale: текущий язык аккаунта, опционально.
    :type locale: :obj:`Literal["ru", "en", "uk"]` or :obj:`None`

    :param client_name: название и версия программы для заголовка `FunPay-Client` (например, `MyBot/1.4.2`),
        опционально.
    :type client_name: :obj:`str` or :obj:`None`
    """

    CATALOG_UPDATE_INTERVAL = 24 * 60 * 60
    """Как часто (в секундах) обновлять каталог игр и разделов через /api/catalog/get."""
    PAUSE_429_START = 5
    """Первая пауза (в секундах) после ответа 429."""
    PAUSE_429_MAX = 300
    """Максимальная пауза (в секундах) после ответа 429."""
    MAX_429_RETRIES = 5
    """Сколько раз :meth:`method` повторяет запрос после ответа 429, прежде чем вернуть этот ответ
    (для адресов из :attr:`UNLIMITED_429_RETRIES_PATHS` - без ограничения)."""
    MAX_429_WAIT = 60
    """Сколько секунд суммарно один вызов :meth:`method` может ждать окончания пауз после 429. Если пауза
    закончится позже, запрос не отправляется: возбуждается :class:`FunPayAPI.common.exceptions.RateLimitedError`
    (для адресов из :attr:`UNLIMITED_429_RETRIES_PATHS` - без ограничения)."""
    UNLIMITED_429_RETRIES_PATHS = ("runner",)
    """Адреса (см. :meth:`_429_key`), запросы к которым после 429 повторяются без ограничения."""
    AFTER_429_SPREAD = 2
    """В пределах скольких секунд распределяются запросы потоков, ожидавших окончания паузы после 429."""
    BUYERS_VIEWING_CACHE_SIZE = 500
    """Сколько последних результатов "Покупатель смотрит" хранить для передачи актуальных тегов."""
    ORDERS_BATCH_SIZE = 100
    """Сколько заказов можно запросить за один раз через /api/orders/get (спецификация v0.4)."""
    RUNNER_MAX_OBJECTS = 10
    """Сколько объектов FunPay обрабатывает за один запрос к runner/ (остальные игнорирует)."""

    def __init__(self, golden_key: str | None, user_agent: str | None = None,
                 requests_timeout: int | float = 10, proxy: Optional[dict] = None,
                 locale: Literal["ru", "en", "uk"] | None = None,
                 max_retries: int = 2, wait_on_429: bool = True, client_name: str | None = None):
        self.golden_key: str = golden_key or ""
        """Токен (golden_key) аккаунта. Пустой - неавторизованный (анонимный) аккаунт, см. :attr:`is_anonymous`."""
        self.wait_on_429: bool = wait_on_429
        """Ждать ли и повторять запрос при получении 429? Если False - 429 возвращается вызывающему сразу."""
        self.user_agent: str | None = user_agent
        """User-agent браузера, с которого был произведен вход в аккаунт."""
        self.client_name: str | None = client_name
        """Название и версия программы для заголовка FunPay-Client."""
        self.requests_timeout: int | float = requests_timeout
        """Тайм-аут ожидания ответа на запросы."""
        self.proxy = proxy
        """Прокси"""
        self.id: int | None = None
        """ID аккаунта."""
        self.username: str | None = None
        """Никнейм аккаунта."""
        self.created_at: datetime | None = None
        """Время регистрации аккаунта (МСК, без tzinfo; по данным последнего вызова :meth:`FunPayAPI.account.Account.get`)."""
        self.banned: bool = False
        """Заблокирован ли аккаунт (по данным последнего вызова :meth:`FunPayAPI.account.Account.get`)."""
        self.ban: dict | None = None
        """Данные блокировки (`expires_at`, `reason`, `comment`) или None."""
        self.on_auth_error: Callable[[exceptions.UnauthorizedError], Any] | None = None
        """Вызывается (если задан) перед возбуждением :class:`FunPayAPI.common.exceptions.UnauthorizedError` /
        :class:`FunPayAPI.common.exceptions.AccountBlockedError` в :meth:`method` и :meth:`get`."""
        self.last_429_err_time: float = 0
        """Время последнего возникновения 429 ошибки"""
        self.last_flood_err_time: float = 0
        """Время последнего возникновения ошибки \"Нельзя отправлять сообщения слишком часто.\""""
        self.last_multiuser_flood_err_time: float = 0
        """Время последнего возникновения ошибки \"Нельзя слишком часто отправлять сообщения разным пользователям.\""""
        self.__locale: Literal["ru", "en", "uk"] | None = None
        """Текущий язык аккаунта."""
        self.__default_locale: Literal["ru", "en", "uk"] | None = locale
        """Язык аккаунта по умолчанию."""
        self.__profile_parse_locale: Literal["ru", "en", "uk"] | None = locale
        """Язык по умолчанию для Account.get_user()"""
        self.__chat_parse_locale: Literal["ru", "en", "uk"] | None = None
        """Язык по умолчанию для Account.get_chat()"""
        # self.__sales_parse_locale: Literal["ru", "en", "uk"] | None = locale #todo
        """Язык по умолчанию для Account.get_sales()"""
        self.__order_parse_locale: Literal["ru", "en", "uk"] | None = None
        """Язык по умолчанию для Account.get_order()"""
        self.__lots_parse_locale: Literal["ru", "en", "uk"] | None = None
        """Язык по умолчанию для Account.get_subcategory_public_lots()"""
        self.__subcategories_parse_locale: Literal["ru", "en", "uk"] | None = None
        """Язык по для получения названий разделов."""
        self.__set_locale: Literal["ru", "en", "uk"] | None = None
        """Язык, на который будет переведем аккаунт при следующем GET-запросе."""
        self.currency: FunPayAPI.types.Currency = FunPayAPI.types.Currency.UNKNOWN
        """Валюта аккаунта"""
        self.csrf_token: str | None = None
        """CSRF токен."""
        self.phpsessid: str | None = None
        """PHPSESSID сессии."""
        self.last_update: int | None = None
        """Последнее время обновления аккаунта."""

        self.__admins: dict[int, tuple[str, str]] = {}
        """Администраторы, сообщения которых видели - ID профиля: (ник, бейдж)"""

        self.__initiated: bool = False
        self.__catalog_update_time: float = 0
        """Время последнего успешного обновления каталога игр и разделов."""
        self.__catalog_lock = threading.Lock()
        self.__429_lock = threading.Lock()
        self.__429_states: dict[str, list[float]] = {}
        """Паузы после 429 по адресам ({адрес: [сколько пауз подряд уже было, время (time.monotonic()), до которого
        запросы к адресу не отправляются, время начала текущей паузы]}). 429 на запросы, отправленные до начала
        текущей паузы, относятся к той же волне."""
        self.__buyers_viewing: OrderedDict[int, types.BuyerViewing] = OrderedDict()
        """Последние полученные данные "Покупатель смотрит" ({ID покупателя: данные}) - для передачи актуальных тегов."""
        self.__buyers_viewing_lock = threading.Lock()

        self.__saved_chats: dict[int, types.ChatShortcut] = {}
        self.__saved_chats_by_node_name: dict[str, types.ChatShortcut] = {}
        """Сохраненные чаты по буквенному ID (users-X-Y)."""
        self.runner: Runner | None = None
        """Объект Runner'а."""
        self.balance: types.Balance | None = None
        """Баланс аккаунта из последнего ответа `/api/account/get` (:meth:`get`): общий баланс и баланс сделок,
        доступный к выводу - None."""
        self._logout_link: str | None = None
        """Ссылка для выхода с аккаунта"""
        self.__categories: list[types.Category] = []
        self.__sorted_categories: dict[int, types.Category] = {}

        self.__subcategories: list[types.SubCategory] = []
        self.__sorted_subcategories: dict[types.SubCategoryTypes, dict[int, types.SubCategory]] = {
            types.SubCategoryTypes.COMMON: {},
            types.SubCategoryTypes.CURRENCY: {}
        }

        self.__bot_character = "⁡"
        """Если сообщение начинается с этого символа, значит оно отправлено ботом."""
        self.__old_bot_character = "⁤"
        """Старое значение self.__bot_character, для корректной маркировки отправки ботом старых сообщений"""
        self.session = requests.Session()
        retry_strategy = _FunPayRetry(
            total=max_retries,
            connect=max_retries,
            read=max_retries,
            redirect=max_retries,
            status=max_retries,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods={"GET", "POST"}
        )
        self.cookies = {}
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("https://", adapter)

    def __update_cookies(self, response: requests.Response) -> None:
        cookies = response.cookies.get_dict()
        for k, v in cookies.items():
            if k == "fav_games":
                continue
            if k == "PHPSESSID":
                self.phpsessid = v
                continue
            self.cookies[k] = v


    def method(self, request_method: Literal["post", "get"], api_method: str, headers: dict, payload: Any,
               exclude_phpsessid: bool = False, raise_not_200: bool = False,
               locale: Literal["ru", "en", "uk"] | None = None) -> requests.Response:
        """
        Отправляет запрос к FunPay. Добавляет в заголовки запроса user_agent и куки.

        :param request_method: метод запроса ("get" / "post").
        :type request_method: :obj:`str` `post` or `get`

        :param api_method: метод API / полная ссылка.
        :type api_method: :obj:`str`

        :param headers: заголовки запроса.
        :type headers: :obj:`dict`

        :param payload: полезная нагрузка.
        :type payload: :obj:`dict`

        :param exclude_phpsessid: исключить ли PHPSESSID из добавляемых куки?
        :type exclude_phpsessid: :obj:`bool`

        :param raise_not_200: возбуждать ли исключение, если статус код ответа != 200?
        :type raise_not_200: :obj:`bool`

        :return: объект ответа.
        :rtype: :class:`requests.Response`
        """
        def update_locale(redirect_url: str):
            for locale in ("en", "uk"):
                if redirect_url.startswith(f"https://funpay.com/{locale}/"):
                    self.__locale = locale
                    return
            if redirect_url.startswith(f"https://funpay.com"):
                self.__locale = "ru"

        if self.user_agent:
            headers["user-agent"] = self.user_agent
        if self.client_name:
            headers["FunPay-Client"] = self.client_name

        if self.is_funpay_api_method(api_method):
            cookies = {"golden_key": self.golden_key} if self.golden_key else {}
            cookies.update(self.cookies)
            if self.phpsessid and not exclude_phpsessid:
                cookies["PHPSESSID"] = self.phpsessid
            link = self.normalize_url(api_method, locale)
        else:
            cookies = {"cookie_prefs": "1"}
            if self.golden_key:
                cookies["golden_key"] = self.golden_key
            cookies.update(self.cookies)
            if self.phpsessid and not exclude_phpsessid:
                cookies["PHPSESSID"] = self.phpsessid

            if request_method == "post" and locale:
                link = self.normalize_url(api_method, locale)
            else:
                link = self.normalize_url(api_method)
            locale = locale or self.__set_locale
            if request_method == "get" and locale and locale != self.locale:
                link += f'{"&" if "?" in link else "?"}setlocale={locale}'

        kwargs = {"method": request_method,
                  "headers": headers,
                  "timeout": self.requests_timeout,
                  "proxies": self.proxy or {},
                  "cookies": cookies}
        redirects = 0
        retries_429 = 0
        response = None
        wait_deadline = time.monotonic() + self.MAX_429_WAIT  # для адресов с ограниченными повторами после 429
        while redirects < 10:
            key = self._429_key(link)
            limited = key not in self.UNLIMITED_429_RETRIES_PATHS
            if self.wait_on_429 and not self.__wait_429_pause(key, wait_deadline if limited else None):
                # пауза для адреса закончится позже, чем этот вызов готов ждать: не отправляем запрос
                state = self.__429_states.get(key)
                raise exceptions.RateLimitedError(link, key, max(state[1] - time.monotonic(), 0) if state else 0)
            sent_at = time.monotonic()
            response = self.session.request(url=link, data=payload, allow_redirects=False, **kwargs)
            self.__update_cookies(response)
            if response.status_code == 429:
                self.last_429_err_time = time.time()
                new_round, wait = self.__register_429(key, sent_at)
                if not self.wait_on_429:
                    break
                if limited and (retries_429 >= self.MAX_429_RETRIES or time.monotonic() + wait > wait_deadline):
                    logger.warning(f"Получен код $YELLOW429 (Too Many Requests)$RESET от FunPay "
                                   f"($YELLOW{link}$RESET). Повторять не буду: запросы к $YELLOW{key}$RESET "
                                   f"приостановлены на $YELLOW{wait:.1f}$RESET сек.")  # locale
                    break
                retries_429 += 1
                if new_round:
                    logger.warning(f"Получен код $YELLOW429 (Too Many Requests)$RESET от FunPay "
                                   f"($YELLOW{link}$RESET). Приостанавливаю запросы к $YELLOW{key}$RESET "
                                   f"на $YELLOW{wait:.1f}$RESET сек.")  # locale
                else:
                    logger.debug(f"Получен код 429 от FunPay ({link}) на запрос, отправленный до начала текущей "
                                 f"паузы. Жду ее окончания ({wait:.1f} сек.).")
                continue  # пауза выдерживается в self.__wait_429_pause() перед повтором
            self.__register_not_429(key, sent_at)
            redirects += 1
            if not (300 <= response.status_code < 400) or 'Location' not in response.headers:
                break
            link = response.headers['Location']
            if link.endswith("account/login"):
                self.__raise_auth_error(exceptions.UnauthorizedError(response))
            if "account/blocked" in link:
                self.__raise_auth_error(exceptions.AccountBlockedError(response))
            update_locale(link)
        else:
            response = self.session.request(url=link, data=payload, allow_redirects=True, **kwargs)
            self.__update_cookies(response)
            if "account/blocked" in response.url:
                self.__raise_auth_error(exceptions.AccountBlockedError(response))

        if response.status_code == 403:
            self.__raise_auth_error(exceptions.UnauthorizedError(response))
        elif response.status_code != 200 and raise_not_200:
            raise exceptions.RequestFailedError(response)
        return response

    def get(self, load_catalog: bool = True) -> Account:
        """
        Получает / обновляет данные об аккаунте через `GET /api/account/get`.
        При первом вызове (и далее не чаще раза в сутки) также загружает каталог игр и разделов
        через `GET /api/catalog/get`.

        :param load_catalog: загружать / обновлять ли каталог игр и разделов. False - например, для проверки
            golden_key временным аккаунтом, каталог которого не нужен.
        :type load_catalog: :obj:`bool`, опционально

        :raises: :class:`FunPayAPI.common.exceptions.UnauthorizedError`, если golden_key недействителен.
        :raises: :class:`FunPayAPI.common.exceptions.AccountBlockedError`, если аккаунт заблокирован.
        :raises: :class:`FunPayAPI.common.exceptions.RequestFailedError`, если получен неуспешный ответ.

        :return: объект аккаунта с обновленными данными.
        :rtype: :class:`FunPayAPI.account.Account`
        """
        response = self.method("get", "api/account/get", {"accept": "application/json"}, {}, raise_not_200=True)
        data = self.__get_api_data(response)

        self.id = data["user_id"]
        self.username = data["username"]
        if data.get("created_at"):
            created_at = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
            self.created_at = created_at.astimezone(timezone(timedelta(hours=3))).replace(tzinfo=None)  # МСК
        if data.get("locale") in ("ru", "en", "uk"):
            self.__locale = data["locale"]
        self.currency = parse_currency(data["currency"]) if data.get("currency") else types.Currency.UNKNOWN
        session = data.get("session") or {}
        self.csrf_token = session.get("csrf_token") or self.csrf_token
        self._logout_link = session.get("logout_url") or self._logout_link
        self.banned = bool(data.get("banned"))
        self.ban = data.get("ban")
        self.balance = self.__parse_api_balance(data)
        if self.banned:
            self.__raise_auth_error(exceptions.AccountBlockedError(response, self.ban))

        if load_catalog:
            try:
                self.__update_catalog()
            except Exception:
                if not self.is_initiated:
                    raise  # без каталога первый запуск не считается успешным
                logger.warning("Не удалось обновить каталог игр и разделов. Повторю при следующем обновлении данных "
                               "аккаунта.")  # locale
                logger.debug("TRACEBACK", exc_info=True)
        if not self.is_initiated:
            self.locale = self.__default_locale

        self.last_update = int(time.time())
        self.__initiated = True
        return self

    @staticmethod
    def _429_key(link: str) -> str:
        """
        Адрес запроса для учета пауз после 429: путь без языкового префикса и параметров, ID в пути заменены на `*`.
        ID - часть пути с цифрами (ID лотов, пользователей) или без строчных букв (ID заказов бывают и без цифр:
        `ABCDEFGH`). Например, `https://funpay.com/en/orders/ABCDEFGH/` -> `orders/*`.
        """
        parts = [i for i in urlparse(link).path.split("/") if i]
        if parts and parts[0] in ("en", "uk"):
            parts = parts[1:]
        return "/".join("*" if any(c.isdigit() for c in i) or not any(c.islower() for c in i) else i
                        for i in parts)

    def __wait_429_pause(self, key: str, deadline: float | None) -> bool:
        """
        Ждет окончания паузы после 429 для адреса key (если она есть). Пауза может быть продлена, пока поток ждет,
        поэтому проверка повторяется. Случайная добавка разносит запросы ожидавших потоков во времени.

        :param deadline: время (time.monotonic()), дольше которого не ждать; None - без ограничения.
        :return: False, если пауза заканчивается позже deadline (тогда не ждет), иначе True.
        """
        while (state := self.__429_states.get(key)) and (delay := state[1] - time.monotonic()) > 0:
            if deadline is not None and state[1] > deadline:
                return False
            time.sleep(delay + random.uniform(0, self.AFTER_429_SPREAD))
        return True

    def __register_429(self, key: str, sent_at: float) -> tuple[bool, float]:
        """
        Учитывает ответ 429 на запрос к адресу key, отправленный в момент sent_at.

        Если запрос отправлен после начала текущей паузы (т.е. повтор после ожидания снова получил 429),
        начинается новая, вдвое более длинная пауза (:attr:`PAUSE_429_START` -> ... -> :attr:`PAUSE_429_MAX`).
        Если запрос был отправлен раньше (одновременные запросы из разных потоков), это та же волна:
        пауза не увеличивается.

        :return: (началась ли новая пауза, сколько секунд осталось до ее окончания).
        """
        with self.__429_lock:
            now = time.monotonic()
            state = self.__429_states.setdefault(key, [0, 0, 0])
            new_round = sent_at >= state[2]
            if new_round:
                state[1] = now + utils.backoff_delay(int(state[0]), self.PAUSE_429_START, self.PAUSE_429_MAX)
                state[0] += 1
                state[2] = now
            return new_round, max(state[1] - now, 0)

    def __register_not_429(self, key: str, sent_at: float) -> None:
        """
        Снимает паузу для адреса key после ответа без 429 на запрос, отправленный после начала текущей паузы
        (ограничение снято - остальным потокам ждать больше не нужно).
        """
        if key not in self.__429_states:
            return
        with self.__429_lock:
            state = self.__429_states.get(key)
            if state and sent_at >= state[2]:
                del self.__429_states[key]

    def __raise_auth_error(self, error: exceptions.UnauthorizedError):
        """
        Вызывает :attr:`on_auth_error` (если задан) и возбуждает переданное исключение.
        """
        if self.on_auth_error:
            try:
                self.on_auth_error(error)
            except:
                logger.debug("TRACEBACK", exc_info=True)
        raise error

    @staticmethod
    def __get_api_data(response: requests.Response) -> Any:
        """
        Проверяет ответ метода /api/* и возвращает поле data.

        :raises: :class:`FunPayAPI.common.exceptions.RequestFailedError`, если ответ неуспешный.
        """
        try:
            json_response = response.json()
        except ValueError:
            raise exceptions.RequestFailedError(response)
        if not isinstance(json_response, dict) or json_response.get("status") != "SUCCESS" or \
                "data" not in json_response:
            raise exceptions.RequestFailedError(response)
        return json_response["data"]

    def runner_request(self, payload: dict) -> requests.Response:
        """
        Отправляет запрос к эндпоинту `runner/` с указанной полезной нагрузкой.

        :param payload: словарь с данными для отправки.
        :type payload: dict

        :return: объект ответа.
        :rtype: requests.Response
        """
        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest"
        }
        payload["csrf_token"] = self.csrf_token
        payload["objects"] = json.dumps(payload.get("objects", []))
        payload["request"] = False if not payload.get("request") else json.dumps(payload["request"])
        response = self.method("post", "runner/", headers, payload, raise_not_200=True)

        return response

    def get_payload_data(self, chats_data: dict[int | str, str | None] | None | list [int | str] = None,
               last_order_event_tag: str | None = None,
               last_msg_event_tag: str | None = None,
               buyer_viewing_ids: list[int | str] | None = None,
               request: None | dict = None, include_runner_context: bool = False,
               events_tag: str | None = None) -> dict:

        objects = []
        if chats_data:
            if include_runner_context and self.runner:
                tags = self.runner.chat_node_tags
                msg_ids = self.runner.last_messages_ids
            else:
                tags, msg_ids = {}, {}

            for chat_id in chats_data:
                # FunPay обновляет теги только по имени чата (users-X-Y) - берем его из списка чатов, если чат там есть
                node = self.get_chat_node_name(chat_id)
                # тег и ID последнего сообщения - только сохраненные: без них "" и 0 (заглушки FunPay запрещает)
                # состояние Runner'а хранится по буквенному ID чата
                objects.append({"type": "chat_node", "id": node, "tag": tags.get(node) or "",
                                "data": {"node": node, "last_message": msg_ids.get(node) or 0, "content": ""}})

        if last_msg_event_tag is not None:
            objects.append({
            "type": "chat_bookmarks",
            "id": self.id,
            "tag": last_msg_event_tag,
            "data": False
        })
        if last_order_event_tag is not None:
            objects.append({
                "type": "orders_counters",
                "id": self.id,
                "tag": last_order_event_tag,
                "data": False
            })
        if events_tag is not None:
            objects.append({"type": "events", "id": self.id, "tag": events_tag})  # без data
        if buyer_viewing_ids:
            # передаем тег из прошлого ответа, если он есть
            objects.extend([{"type": "c-p-u", "id": str(i), "data": False,
                             "tag": getattr(self.__buyers_viewing.get(int(i)), "tag", None) or ""}
                            for i in buyer_viewing_ids])
        return {
            "objects": objects,
            "request": request
        }

    def abuse_runner(self, chats_data: dict[int | str, str | None] | None = None,
               last_order_event_tag: str | None = None,
               last_msg_event_tag: str | None = None,
               buyer_viewing_ids: list[int | str] | None = None,
               request: None | dict = None, include_runner_context: bool = False,
               events_tag: str | None = None) -> requests.Response:
        """
        Формирует и добавляет запрос в очередь Runner, дожидается ответа.
        ВНИМАНИЕ! В ответе могут присутствовать данные, полученные для других запросов Runner-a

        :param chats_data: словарь с ID чатов и никнеймами собеседников (None, если никнейм неизвестен).
        :type chats_data: dict[int | str, str | None] | None

        :param last_order_event_tag: тег последнего события заказа, если нужно отслеживать изменения в заказах.
        :type last_order_event_tag: str | None

        :param last_msg_event_tag: тег последнего события сообщения, если нужно отслеживать список диалогов.
        :type last_msg_event_tag: str | None

        :param buyer_viewing_ids: список ID покупателей, у которых нужно получить "Покупатель смотрит".
        :type buyer_viewing_ids: list[int | str] | None

        :param request: дополнительный объект запроса (отправка сообщений).
        :type request: dict | None

        :param events_tag: тег ленты событий аккаунта, если нужно узнавать о новых событиях.
        :type events_tag: str | None

        :raises: :class:`ValueError`, если объектов в запросе больше :attr:`RUNNER_MAX_OBJECTS`.

        :return: результат выполнения запроса через `runner.get_result`.
        :rtype: requests.Response
        """

        payload_data = self.get_payload_data(chats_data, last_order_event_tag, last_msg_event_tag,
                                             buyer_viewing_ids, request, include_runner_context = include_runner_context,
                                             events_tag=events_tag)
        if len(payload_data["objects"]) > self.RUNNER_MAX_OBJECTS:
            # лишние объекты FunPay молча проигнорировал бы - вместо пустых данных сразу сообщаем об ошибке
            raise ValueError(f"Слишком много объектов в запросе к runner/: {len(payload_data['objects'])} "
                             f"(максимум {self.RUNNER_MAX_OBJECTS}).")
        if self.runner:
            return self.runner.get_result(payload_data)
        else:
            return self.runner_request(payload_data)

    def get_subcategory_public_lots(self, subcategory_type: enums.SubCategoryTypes, subcategory_id: int,
                                    locale: Literal["ru", "en", "uk"] | None = None) -> list[types.LotShortcut]:
        """
        Получает список всех опубликованных лотов переданной подкатегории.

        :param subcategory_type: тип подкатегории.
        :type subcategory_type: :class:`FunPayAPI.enums.SubCategoryTypes`

        :param subcategory_id: ID подкатегории.
        :type subcategory_id: :obj:`int`

        :return: список всех опубликованных лотов переданной подкатегории.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.LotShortcut`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        meth = f"lots/{subcategory_id}/" if subcategory_type is enums.SubCategoryTypes.COMMON else f"chips/{subcategory_id}/"
        if not locale:
            locale = self.__lots_parse_locale
        response = self.method("get", meth, {"accept": "*/*"}, {}, raise_not_200=True, locale=locale)
        if locale:
            self.locale = self.__default_locale
        html_response = response.content.decode()
        parser = BeautifulSoup(html_response, "lxml")

        username = parser.find("div", {"class": "user-link-name"})
        if not username:
            self.__raise_auth_error(exceptions.UnauthorizedError(response))

        self.__update_csrf_token(parser)
        offers = parser.find_all("a", {"class": "tc-item"})
        if not offers:
            return []

        subcategory_obj = self.get_subcategory(subcategory_type, subcategory_id)
        result = []
        sellers = {}
        currency = None
        for offer in offers:
            offer_id = offer["href"].split("id=")[1]
            promo = 'offer-promo' in offer.get('class', [])
            description = offer.find("div", {"class": "tc-desc-text"})
            description = description.text if description else None
            server = offer.find("div", class_="tc-server")
            server = server.text if server else None
            side = offer.find("div", class_="tc-side")
            side = side.text if side else None
            tc_price = offer.find("div", {"class": "tc-price"})
            if subcategory_type is types.SubCategoryTypes.COMMON:
                price = float(tc_price["data-s"])
            else:
                price = float(tc_price.find("div").text.rsplit(maxsplit=1)[0].replace(" ", ""))
            if currency is None:
                currency = parse_currency(tc_price.find("span", class_="unit").text)
                if self.currency != currency:
                    self.currency = currency
            seller_soup = offer.find("div", class_="tc-user")
            attributes = {k.replace("data-", "", 1): int(v) if v.isdigit() else v for k, v in offer.attrs.items()
                          if k.startswith("data-")}

            auto = attributes.get("auto") == 1
            tc_amount = offer.find("div", class_="tc-amount")
            amount = tc_amount.text.replace(" ", "") if tc_amount else None
            amount = int(amount) if amount and amount.isdigit() else None
            seller_key = str(seller_soup)
            if seller_key not in sellers:
                online = False
                if attributes.get("online") == 1:
                    online = True
                seller_body = offer.find("div", class_="media-body")
                username = seller_body.find("div", class_="media-user-name").text.strip()
                rating_stars = seller_body.find("div", class_="rating-stars")
                if rating_stars is not None:
                    rating_stars = len(rating_stars.find_all("i", class_="fas"))
                k_reviews = seller_body.find("div", class_="media-user-reviews")
                if k_reviews:
                    k_reviews = "".join([i for i in k_reviews.text if i.isdigit()])
                k_reviews = int(k_reviews) if k_reviews else 0
                user_id = int(seller_body.find("span", class_="pseudo-a")["data-href"].split("/")[-2])
                seller = types.SellerShortcut(user_id, username, online, rating_stars, k_reviews, seller_key)
                sellers[seller_key] = seller
            else:
                seller = sellers[seller_key]
            for i in ("online", "auto", "user"):
                if i in attributes:
                    del attributes[i]

            lot_obj = types.LotShortcut(offer_id, server, side, description, amount, price, currency, subcategory_obj,
                                        seller,
                                        auto, promo, attributes, str(offer))
            result.append(lot_obj)
        return result

    def get_my_subcategory_lots(self, subcategory_id: int,
                                locale: Literal["ru", "en", "uk"] | None = None) -> list[types.MyLotShortcut]:
        """
        :param subcategory_id: ID подкатегории.
        :type subcategory_id: :obj:`int`

        :return: список лотов переданной подкатегории на аккаунте.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.MyLotShortcut`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        meth = f"lots/{subcategory_id}/trade"
        if not locale:
            locale = self.__lots_parse_locale
        response = self.method("get", meth, {"accept": "*/*"}, {}, raise_not_200=True, locale=locale)
        if locale:
            self.locale = self.__default_locale
        html_response = response.content.decode()
        parser = BeautifulSoup(html_response, "lxml")

        username = parser.find("div", {"class": "user-link-name"})
        if not username:
            self.__raise_auth_error(exceptions.UnauthorizedError(response))

        self.__update_csrf_token(parser)
        offers = parser.find_all("a", class_="tc-item")
        if not offers:
            return []

        subcategory_obj = self.get_subcategory(enums.SubCategoryTypes.COMMON, subcategory_id)
        result = []
        currency = None
        for offer in offers:
            offer_id = offer["data-offer"]
            description = offer.find("div", {"class": "tc-desc-text"})
            description = description.text if description else None
            server = offer.find("div", class_="tc-server")
            server = server.text if server else None
            side = offer.find("div", class_="tc-side")
            side = side.text if side else None
            tc_price = offer.find("div", class_="tc-price")
            price = float(tc_price["data-s"])
            if currency is None:
                currency = parse_currency(tc_price.find("span", class_="unit").text)
                if self.currency != currency:
                    self.currency = currency
            auto = bool(tc_price.find("i", class_="auto-dlv-icon"))
            tc_amount = offer.find("div", class_="tc-amount")
            amount = tc_amount.text.replace(" ", "") if tc_amount else None
            amount = int(amount) if amount and amount.isdigit() else None
            active = "warning" not in offer.get("class", [])
            lot_obj = types.MyLotShortcut(offer_id, server, side, description, amount, price, currency, subcategory_obj,
                                          auto, active, str(offer))
            result.append(lot_obj)
        return result

    def get_lot_page(self, lot_id: int, locale: Literal["ru", "en", "uk"] | None = None):
        """
        Возвращает страницу лота.

        Для анонимного аккаунта (без golden_key, см. :attr:`is_anonymous`) инициализация через
        :meth:`get` не требуется: страница лота публична.

        :param lot_id: ID лота.
        :type lot_id: :obj:`int` or :obj:`str`

        :return: объект страницы лота.
        :rtype: :class:`FunPayAPI.types.lotPage`

        :raises RequestFailedError: если запрос завершился не кодом 200 (у несуществующего лота - 404).
        """
        anonymous = self.is_anonymous
        if not anonymous and not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        headers = {
            "accept": "*/*"
        }
        response = self.method("get", f"lots/offer?id={lot_id}", headers, {}, raise_not_200=True,
                               locale=locale)
        if locale:
            self.locale = self.__default_locale
        html_response = response.content.decode()
        parser = BeautifulSoup(html_response, "lxml")
        if not anonymous:
            username = parser.find("div", {"class": "user-link-name"})
            if not username:
                self.__raise_auth_error(exceptions.UnauthorizedError(response))

            self.__update_csrf_token(parser)

        back_link = parser.find("a", class_="js-back-link")
        if back_link is None:
            raise exceptions.RequestFailedError(response)
        subcategory_id = int(back_link['href'].split("/")[-2])
        chat_header = parser.find("div", class_="chat-header")
        if chat_header:
            seller = chat_header.find("div", class_="media-user-name").find("a")
            seller_id = int(seller["href"].split("/")[-2])
            seller_username = seller.text
        else:
            seller_id = self.id
            seller_username = self.username

        short_description = None
        detailed_description = None
        image_urls = []
        for param_item in parser.find_all("div", class_="param-item"):
            if param_name := param_item.find("h5"):
                if param_name.text in ("Краткое описание", "Короткий опис", "Short description"):
                    short_description = param_item.find("div").text
                elif param_name.text in ("Подробное описание", "Докладний опис", "Detailed description"):
                    detailed_description = param_item.find("div").text
                elif param_name in ("Картинки", "Зображення", "Images"):
                    photos = param_item.find_all("a", class_="attachments-thumb")
                    if photos:
                        image_urls = [photo.get("href") for photo in photos]

        price, price_currency = self.__parse_lot_page_price(parser)

        return types.LotPage(lot_id, self.get_subcategory(enums.SubCategoryTypes.COMMON, subcategory_id),
                             short_description, detailed_description, image_urls, seller_id, seller_username,
                             subcategory_id, price, price_currency)

    @staticmethod
    def __parse_lot_page_price(parser: BeautifulSoup) -> tuple[float | None, types.Currency]:
        """
        Цена «от» и её валюта из формы покупки (то же значение, что в таблице раздела).
        Цена способа оплаты - произведение чисел из его data-factors, цена «от» - минимум по способам оплаты
        в валюте страницы. Валюта страницы - из «Не выбран - от 974.64 ₽» (в списке есть способы и в других валютах).
        """
        option = parser.find("option", {"value": "0"})
        if option is None or not option.get("data-content"):
            return None, types.Currency.UNKNOWN
        currency = parse_currency(BeautifulSoup(option["data-content"], "lxml").get_text(" ", strip=True).split()[-1])
        if currency == types.Currency.UNKNOWN:
            return None, currency
        prices = []
        for option in parser.find_all("option", {"data-cy": currency.code}):
            if factors := option.get("data-factors"):
                prices.append(math.prod(float(i) for i in factors.split(",")))
        return (min(prices) if prices else None), currency

    @staticmethod
    def __parse_api_balance(data: dict) -> types.Balance:
        """
        Формирует баланс из поля data ответа `/api/account/get`.
        Доступного к выводу баланса в ответе нет - available_* равны None. Валюты, которой нет в ответе, - None.
        """
        def amount(balances: dict | None, code: str) -> float | None:
            value = ((balances or {}).get(code) or {}).get("amount")
            return float(value) if value is not None else None

        total = data.get("balances")
        deals = (data.get("deal") or {}).get("balances")  # баланс сделок - только в рублях
        return types.Balance(amount(total, "RUB"), None, amount(total, "USD"), None, amount(total, "EUR"), None,
                             amount(deals, "RUB"))

    def get_api_balance(self) -> types.Balance:
        """
        Получает баланс пользователя через `/api/account/get`: общий баланс и баланс сделок
        (доступный к выводу баланс - None). Заодно обновляет данные аккаунта (см. :meth:`get`).

        :return: информацию о балансе пользователя.
        :rtype: :class:`FunPayAPI.types.Balance`
        """
        return self.get().balance

    def get_balance(self, lot_id: int) -> types.Balance:
        """
        Получает информацию о балансе пользователя со страницы лота: общий и доступный к выводу баланс
        (баланс сделок - None).

        :param lot_id: ID лота, на котором проверять баланс.
        :type lot_id: :obj:`int`, опционально

        :return: информацию о балансе пользователя.
        :rtype: :class:`FunPayAPI.types.Balance`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        response = self.method("get", f"lots/offer?id={lot_id}", {"accept": "*/*"}, {}, raise_not_200=True)
        html_response = response.content.decode()
        parser = BeautifulSoup(html_response, "lxml")

        username = parser.find("div", {"class": "user-link-name"})
        if not username:
            self.__raise_auth_error(exceptions.UnauthorizedError(response))

        self.__update_csrf_token(parser)

        balances = parser.find("select", {"name": "method"})
        balance = types.Balance(float(balances["data-balance-total-rub"]), float(balances["data-balance-rub"]),
                                float(balances["data-balance-total-usd"]), float(balances["data-balance-usd"]),
                                float(balances["data-balance-total-eur"]), float(balances["data-balance-eur"]))
        return balance

    def get_chat_history(self, chat_id: int | str, last_message_id: int | None = None,
                         interlocutor_username: Optional[str] = None, from_id: int = 0) -> list[types.Message]:
        """
        Получает историю указанного чата (до 100 последних сообщений).

        :param chat_id: ID чата (или его текстовое обозначение).
        :type chat_id: :obj:`int` or :obj:`str`

        :param last_message_id: ID сообщения, с которого начинать историю (фильтр FunPay).
        :type last_message_id: :obj:`int` or None

        :param interlocutor_username: никнейм собеседника. Не нужно указывать для получения истории публичного чата.
            Так же не обязательно, но желательно указывать для получения истории личного чата.
        :type interlocutor_username: :obj:`str` or :obj:`None`, опционально.

        :param from_id: все сообщения с ID < переданного не попадут в возвращаемый список сообщений.
        :type from_id: :obj:`int`, опционально.

        :return: история указанного чата.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.Message`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        if last_message_id is None:
            return self.get_chats_histories({chat_id: interlocutor_username}).get(chat_id, [])

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest"
        }
        payload = {
            "node": chat_id,
            "last_message": last_message_id
        }
        response = self.method("get", f"chat/history?node={chat_id}&last_message={last_message_id}",
                               headers, payload, raise_not_200=True)

        json_response = response.json()
        if not json_response.get("chat") or not json_response["chat"].get("messages"):
            return []
        chat_id = json_response["chat"]["node"]["id"]
        if json_response["chat"]["node"]["silent"]:
            interlocutor_id = None
            is_private = False
        else:
            interlocutors = json_response["chat"]["node"]["name"].split("-")[1:]
            interlocutors.remove(str(self.id))
            interlocutor_id = int(interlocutors[0])
            is_private = True
            if not interlocutor_username and (chat_shortcut := self.get_chat_by_id(chat_id)):
                interlocutor_username = chat_shortcut.name

        return self.__parse_messages(json_response["chat"]["messages"], chat_id,
                                     interlocutor_id,
                                     interlocutor_username, from_id, is_private,
                                     node_name=json_response["chat"]["node"].get("name"))

    def parse_chats_histories(self, chats_data: dict[int | str, str | None] | list [int | str],
                              objects: list[dict],
                              tags: dict[int | str, str | None] | None = None) -> dict[int | str, list[types.Message]]:
        """
        Разбирает объекты истории чатов и формирует словарь сообщений по каждому чату.

        Для каждого объекта типа `chat_node`:
        - проверяет наличие данных,
        - определяет идентификатор и имя собеседника,
        - обрабатывает сообщения через `__parse_messages`,
        - учитывает приватные и "тихие" чаты (`silent`).

        :param chats_data: словарь с ID чатов и никнеймами собеседников (None, если никнейм неизвестен).
        :type chats_data: dict[int | str, str | None]

        :param objects: список объектов из ответа сервера `runner` для анализа.
        :type objects: list[dict]

        :param tags: если передан, сюда записываются теги вернувшихся чатов ({ID чата: тег}); None - чат
            недоступен в текущей сессии (data: false).
        :type tags: dict[int | str, str | None] | None

        :return: словарь с историями сообщений по каждому чату в формате {ID чата: список сообщений `types.Message`}.
        :rtype: dict[int | str, list[types.Message]]
        """

        result = {}
        for i in objects:
            if i.get("type") == "chat_node":
                if not i.get("data"):
                    id_ = i.get("id")
                    if isinstance(id_, str) and id_.isdigit() or isinstance(id_, int):
                        result_ids = (int(id_), str(id_))
                    else:
                        # чат запрошен по имени (users-X-Y), а в chats_data он может быть под числовым ID
                        result_ids = (id_, *self.__chat_ids_by_name(id_))
                    for result_id in result_ids:
                        if result_id in chats_data:
                            result[result_id] = []
                            if tags is not None:
                                tags[result_id] = None
                    continue

                name = i["data"]["node"]["name"]
                id_ = i["data"]["node"]["id"]
                tag = i["tag"]
                result_ids = {name, str(id_), id_} & set(chats_data.keys() if isinstance(chats_data, dict) else chats_data)
                for result_id in result_ids:
                    if tags is not None:
                        tags[result_id] = tag
                    if i["data"]["node"]["silent"]:
                        interlocutor_id = None
                        interlocutor_name = None
                    else:
                        interlocutors = name.split("-")[1:]
                        interlocutors.remove(str(self.id))
                        interlocutor_id = int(interlocutors[0])
                        interlocutor_name = chats_data.get(result_id) if isinstance(chats_data, dict) else None
                        if not interlocutor_name and (chat_shortcut:=self.get_chat_by_id(id_)):
                            interlocutor_name = chat_shortcut.name
                    messages = self.__parse_messages(i["data"]["messages"], id_, interlocutor_id,
                                                     interlocutor_name, is_private=not i["data"]["node"]["silent"], tag=tag,
                                                     node_name=name)
                    result[result_id] = messages
        return result

    def __chat_ids_by_name(self, name: str) -> list[int]:
        """Числовые ID сохраненных чатов с именем name (users-X-Y)."""
        if not isinstance(name, str):
            return []
        return [chat_id for chat_id, chat in self.__saved_chats.items() if chat.node_name == name]

    def get_chat_node_name(self, chat_id: int | str) -> int | str:
        """
        Возвращает буквенный ID чата (users-X-Y) по его числовому ID, если чат есть в сохраненном списке чатов.
        Иначе возвращает переданный ID без изменений.

        :param chat_id: числовой или буквенный ID чата.
        :type chat_id: :obj:`int` or :obj:`str`

        :rtype: :obj:`int` or :obj:`str`
        """
        if isinstance(chat_id, str) and not chat_id.isdigit():
            return chat_id
        chat = self.__saved_chats.get(int(chat_id))
        return (chat.node_name if chat else None) or chat_id

    def get_chat_by_node_name(self, node_name: str) -> types.ChatShortcut | None:
        """
        Возвращает сохраненный чат по его буквенному ID (data-name, например users-123-456).

        :param node_name: буквенный ID чата.
        :type node_name: :obj:`str`

        :return: объект чата или None, если такой чат не сохранен.
        :rtype: :class:`FunPayAPI.types.ChatShortcut` or :obj:`None`
        """
        return self.__saved_chats_by_node_name.get(node_name)

    def get_chats_histories(self, chats_data: dict[int | str, str | None], include_runner_context: bool = False,
                            tags: dict[int | str, str | None] | None = None) -> dict[int | str, list[types.Message]]:
        """
        Получает историю сообщений сразу нескольких чатов
        (до 50 сообщений на личный чат, до 25 сообщений на публичный чат).

        :param chats_data: ID чатов и никнеймы собеседников (None, если никнейм неизвестен)\n
            Например: {48392847: "SLLMK", 58392098: "Amongus", 38948728: None}
        :type chats_data: :obj:`dict` {:obj:`int` or :obj:`str`: :obj:`str` or :obj:`None`}

        :param tags: если передан, сюда записываются теги вернувшихся чатов (см. :meth:`parse_chats_histories`).
        :type tags: dict[int | str, str | None] | None

        :return: словарь с историями чатов в формате {ID чата: [список сообщений]}
        :rtype: :obj:`dict` {:obj:`int`: :obj:`list` of :class:`FunPayAPI.types.Message`}
        """
        response = self.abuse_runner(chats_data=chats_data, include_runner_context=include_runner_context)
        objects = response.json()["objects"]
        return self.parse_chats_histories(chats_data, objects, tags)


    def upload_image(self, image: str | IO[bytes], type_: Literal["chat", "offer"] = "chat") -> int:
        """
        Выгружает изображение на сервер FunPay для дальнейшей отправки в качестве сообщения.
        Для отправки изображения в чат рекомендуется использовать метод :meth:`FunPayAPI.account.Account.send_image`.

        :param image: путь до изображения или представление изображения в виде байтов.
        :type image: :obj:`str` or :obj:`bytes`

        :param type_: куда грузим изображение? ("chat" / "offer").
        :type type_: :obj:`str` `chat` or `offer`

        :return: ID изображения на серверах FunPay.
        :rtype: :obj:`int`
        """

        assert type_ in ("chat", "offer")

        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        if isinstance(image, str):
            with open(image, "rb") as f:
                img = f.read()
        else:
            img = image

        fields = {
            'file': ("Отправлено_с_помощью_бота_FunPay_Cardinal.png", img, "image/png"),
            'file_id': "0"
        }
        boundary = '----WebKitFormBoundary' + ''.join(random.sample(string.ascii_letters + string.digits, 16))
        m = MultipartEncoder(fields=fields, boundary=boundary)

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest",
            "content-type": m.content_type,
        }
        # file/addChatImage, file/addOfferImage
        response = self.method("post", f"file/add{type_.title()}Image", headers, m)

        if response.status_code == 400:
            try:
                json_response = response.json()
                message = json_response.get("msg")
                raise exceptions.ImageUploadError(response, message)
            except requests.exceptions.JSONDecodeError:
                raise exceptions.ImageUploadError(response, None)
        elif response.status_code != 200:
            raise exceptions.RequestFailedError(response)

        if not (document_id := response.json().get("fileId")):
            raise exceptions.ImageUploadError(response, None)
        return int(document_id)

    def send_message(self, chat_id: int | str, text: Optional[str] = None, chat_name: Optional[str] = None,
                     interlocutor_id: Optional[int] = None,
                     image_id: Optional[int] = None, add_to_ignore_list: bool = True,
                     update_last_saved_message: bool = False, leave_as_unread: bool = False) -> types.Message:
        """
        Отправляет сообщение в чат.

        :param chat_id: ID чата.
        :type chat_id: :obj:`int` or :obj:`str`

        :param text: текст сообщения.
        :type text: :obj:`str` or :obj:`None`, опционально

        :param chat_name: название чата (для возвращаемого объекта сообщения) (не нужно для отправки сообщения в публичный чат).
        :type chat_name: :obj:`str` or :obj:`None`, опционально

        :param interlocutor_id: ID собеседника (не нужно для отправки сообщения в публичный чат).
        :type interlocutor_id: :obj:`int` or :obj:`None`, опционально

        :param image_id: ID изображения. Доступно только для личных чатов.
        :type image_id: :obj:`int` or :obj:`None`, опционально

        :param add_to_ignore_list: добавлять ли ID отправленного сообщения в игнорируемый список Runner'а?
        :type add_to_ignore_list: :obj:`bool`, опционально

        :param update_last_saved_message: обновлять ли последнее сохраненное сообщение на отправленное в Runner'е?
        :type update_last_saved_message: :obj:`bool`, опционально.

        :param leave_as_unread: оставлять ли сообщение непрочитанным при отправке?
        :type leave_as_unread: :obj:`bool`, опционально

        :return: экземпляр отправленного сообщения.
        :rtype: :class:`FunPayAPI.types.Message`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        # какие сообщения вернуть, определяет объект chat_node (с сохраненным тегом и last_message)
        request = {
            "action": "chat_message",
            "data": {"node": chat_id, "last_message": 0, "content": text}
        }

        if image_id is not None:
            request["data"]["image_id"] = image_id
            request["data"]["content"] = ""
        else:
            request["data"]["content"] = f"{self.__bot_character}{text}" if text else ""

        chats_data = None if leave_as_unread else {chat_id: chat_name}

        # чат передаем с сохраненным тегом - так FunPay вернет отправленное сообщение в том же ответе,
        # не выгружая всю историю
        response = self.abuse_runner(chats_data=chats_data, request=request, include_runner_context=True)
        json_response = response.json()
        if not (resp := json_response.get("response")):
            raise exceptions.MessageNotDeliveredError(response, None, chat_id)

        if (error_text := resp.get("error")) is not None:
            if error_text in ("Нельзя отправлять сообщения слишком часто.",
                              "You cannot send messages too frequently.",
                              "Не можна надсилати повідомлення занадто часто."):
                self.last_flood_err_time = time.time()
            elif error_text in ("Нельзя слишком часто отправлять сообщения разным пользователям.",
                                "Не можна надто часто надсилати повідомлення різним користувачам.",
                                "You cannot message multiple users too frequently."):
                self.last_multiuser_flood_err_time = time.time()
            raise exceptions.MessageNotDeliveredError(response, error_text, chat_id)
        obj = next(iter([i for i in json_response["objects"] if (i["type"] == "chat_node" and i.get("data")
                                                                  and i["data"].get("messages")
                                                                  and (chat_id in (i["data"]["node"]["id"],
                                                                   str(i["data"]["node"]["id"]),
                                                                   i["data"]["node"]["name"])))]), None)
        is_private_chat = True
        if obj is None:
            message_text = text
            fake_html = f"""
            <div class="chat-msg-item" id="message-0000000000">
                <div class="chat-message">
                    <div class="chat-msg-body">
                        <div class="chat-msg-text">{message_text}</div>
                    </div>
                </div>
            </div>
            """
            message_obj = types.Message(0, message_text, chat_id, chat_name, interlocutor_id, self.username, self.id,
                                        fake_html, None,
                                        None, node_name=chat_id if isinstance(chat_id, str) and not chat_id.isdigit() else None)
        else:
            tag = obj["tag"]
            mes = obj["data"]["messages"][-1]
            parser = BeautifulSoup(mes["html"].replace("<br>", "\n"), "lxml")
            image_name = None
            image_link = None
            message_text = None
            chat_id = obj["data"]["node"]["id"]
            is_private_chat = not obj["data"]["node"]["silent"]

            try:
                if image_tag := parser.find("a", {"class": "chat-img-link"}):
                    image_name = image_tag.find("img")
                    image_name = image_name.get('alt') if image_name else None
                    image_link = image_tag.get("href")
                else:
                    message_text = parser.find("div", {"class": "chat-msg-text"}).text. \
                        replace(self.__bot_character, "", 1)
            except Exception as e:
                logger.debug("SEND_MESSAGE RESPONSE")
                logger.debug(response.content.decode())
                raise e
            message_obj = types.Message(int(mes["id"]), message_text, chat_id, chat_name, interlocutor_id,
                                        self.username, self.id,
                                        mes["html"], image_link, image_name, tag=tag,
                                        node_name=obj["data"]["node"].get("name") or None)
        # состояние Runner'а хранится по буквенному ID чата (users-X-Y): берем его из ответа, иначе - переданный ID
        runner_chat_id = obj["data"]["node"]["name"] if obj is not None else chat_id
        if isinstance(runner_chat_id, str) and runner_chat_id.isdigit():
            runner_chat_id = int(runner_chat_id)
        if self.runner and is_private_chat and self.chat_id_private(runner_chat_id):
            if add_to_ignore_list and message_obj.id:
                self.runner.mark_as_by_bot(runner_chat_id, message_obj.id)
            if update_last_saved_message:
                self.runner.update_last_message(runner_chat_id, message_obj.id, message_obj.text)
        return message_obj

    def send_image(self, chat_id: int, image: int | str | IO[bytes], chat_name: Optional[str] = None,
                   interlocutor_id: Optional[int] = None,
                   add_to_ignore_list: bool = True, update_last_saved_message: bool = False,
                   leave_as_unread: bool = False) -> types.Message:
        """
        Отправляет изображение в чат. Доступно только для личных чатов.

        :param chat_id: ID чата.
        :type chat_id: :obj:`int`

        :param image: ID изображения / путь до изображения / изображение в виде байтов.
            Если передан путь до изображения или представление изображения в виде байтов, сначала оно будет выгружено
            с помощью метода :meth:`FunPayAPI.account.Account.upload_image`.
        :type image: :obj:`int` or :obj:`str` or :obj:`bytes`

        :param chat_name: Название чата (никнейм собеседника). Нужен для возвращаемого объекта.
        :type chat_name: :obj:`str` or :obj:`None`, опционально

        :param interlocutor_id: ID собеседника (не нужно для отправки сообщения в публичный чат).
        :type interlocutor_id: :obj:`int` or :obj:`None`, опционально

        :param add_to_ignore_list: добавлять ли ID отправленного сообщения в игнорируемый список Runner'а?
        :type add_to_ignore_list: :obj:`bool`, опционально

        :param update_last_saved_message: обновлять ли последнее сохраненное сообщение на отправленное в Runner'е?
        :type update_last_saved_message: :obj:`bool`, опционально

        :param leave_as_unread: оставлять ли сообщение непрочитанным при отправке?
        :type leave_as_unread: :obj:`bool`, опционально

        :return: объект отправленного сообщения.
        :rtype: :class:`FunPayAPI.types.Message`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        if not isinstance(image, int):
            image = self.upload_image(image, type_="chat")
        result = self.send_message(chat_id, None, chat_name, interlocutor_id,
                                   image, add_to_ignore_list, update_last_saved_message,
                                   leave_as_unread)
        return result

    def send_review(self, order_id: str, text: str, rating: Literal[1, 2, 3, 4, 5] = 5) -> str:
        """
        Отправляет / редактирует отзыв / ответ на отзыв.

        :param order_id: ID заказа.
        :type order_id: :obj:`str`

        :param text: текст отзыва.
        :type text: :obj:`str`

        :param rating: рейтинг (от 1 до 5).
        :type rating: :obj:`int`, опционально

        :return: ответ FunPay (HTML-код блока отзыва).
        :rtype: :obj:`str`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest"
        }
        text = text.strip()
        payload = {
            "authorId": self.id,
            "text": f"{text}{self.__bot_character}" if text else text,
            "rating": rating or "",
            "csrf_token": self.csrf_token,
            "orderId": order_id
        }

        response = self.method("post", "orders/review", headers, payload)
        if response.status_code == 400:
            json_response = response.json()
            msg = json_response.get("msg")
            raise exceptions.FeedbackEditingError(response, msg, order_id)
        elif response.status_code != 200:
            raise exceptions.RequestFailedError(response)

        return response.json().get("content")

    def delete_review(self, order_id: str) -> str:
        """
        Удаляет отзыв / ответ на отзыв.

        :param order_id: ID заказа.
        :type order_id: :obj:`str`

        :return: ответ FunPay (HTML-код блока отзыва).
        :rtype: :obj:`str`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest"
        }
        payload = {
            "authorId": self.id,
            "csrf_token": self.csrf_token,
            "orderId": order_id
        }

        response = self.method("post", "orders/reviewDelete", headers, payload)

        if response.status_code == 400:
            json_response = response.json()
            msg = json_response.get("msg")
            raise exceptions.FeedbackEditingError(response, msg, order_id)
        elif response.status_code != 200:
            raise exceptions.RequestFailedError(response)

        return response.json().get("content")

    def refund(self, order_id):
        """
        Оформляет возврат средств за заказ.

        :param order_id: ID заказа.
        :type order_id: :obj:`str`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
        }

        payload = {
            "id": order_id,
            "csrf_token": self.csrf_token
        }

        response = self.method("post", "orders/refund", headers, payload, raise_not_200=True)

        if response.json().get("error"):
            raise exceptions.RefundError(response, response.json().get("msg"), order_id)

    def get_raise_modal(self, category_id: int) -> dict:
        """
        Отправляет запрос на получение modal-формы для поднятия лотов категории (игры).
        !ВНИМАНИЕ! Если на аккаунте только 1 подкатегория, относящаяся переданной категории (игре),
        то FunPay поднимет лоты данной подкатегории без отправления modal-формы с выбором других подкатегорий.

        :param category_id: ID категории (игры).
        :type category_id: :obj:`int`

        :return: ответ FunPay.
        :rtype: :obj:`dict`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        category = self.get_category(category_id)
        subcategory = category.get_subcategories()[0]
        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest"
        }
        payload = {
            "game_id": category_id,
            "node_id": subcategory.id
        }
        response = self.method("post", "https://funpay.com/lots/raise", headers, payload, raise_not_200=True)
        json_response = response.json()
        return json_response

    def raise_lots(self, category_id: int, subcategories: Optional[list[int | types.SubCategory]] = None,
                   exclude: list[int] | None = None) -> int:
        """
        Поднимает все лоты всех подкатегорий переданной категории (игры).

        :param category_id: ID категории (игры).
        :type category_id: :obj:`int`

        :param subcategories: список подкатегорий, которые необходимо поднять. Если не указаны, поднимутся все
            подкатегории переданной категории.
        :type subcategories: :obj:`list` of :obj:`int` or :class:`FunPayAPI.types.SubCategory`

        :param exclude: ID подкатегорий, которые не нужно поднимать.
        :type exclude: :obj:`list` of :obj:`int`, опционально.

        :return: через сколько секунд можно повторно поднимать лоты?
        :rtype: :obj:`int`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        if not (category := self.get_category(category_id)):
            raise Exception("Not Found")  # todo

        exclude = exclude or []
        if subcategories:
            subcats = []
            for i in subcategories:
                if isinstance(i, types.SubCategory):
                    if i.type is types.SubCategoryTypes.COMMON and i.category.id == category.id and i.id not in exclude:
                        subcats.append(i)
                else:
                    if not (subcat := category.get_subcategory(types.SubCategoryTypes.COMMON, i)):
                        continue
                    subcats.append(subcat)
        else:
            subcats = [i for i in category.get_subcategories() if
                       i.type is types.SubCategoryTypes.COMMON and i.id not in exclude]

        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest"
        }
        payload = {
            "game_id": category_id,
            "node_id": subcats[0].id,
            "node_ids[]": [i.id for i in subcats]
        }

        response = self.method("post", "lots/raise", headers, payload, raise_not_200=True)
        json_response = response.json()
        logger.debug(f"Ответ FunPay (поднятие категорий): {json_response}.")  # locale
        wait_time = json_response.get("wait")
        if not json_response.get("error") and not json_response.get("url"):
            return wait_time
        elif json_response.get("url"):
            raise exceptions.RaiseError(response, category, json_response.get("url"), wait_time or 7200)
        elif json_response.get("error") and json_response.get("msg") and \
                any([i in json_response.get("msg") for i in ("Подождите ", "Please wait ", "Зачекайте ")]):
            raise exceptions.RaiseError(response, category, json_response.get("msg"),
                                        wait_time or utils.parse_wait_time(json_response.get("msg")))
        else:
            raise exceptions.RaiseError(response, category, json_response.get("msg"), wait_time)

    def get_user(self, user_id: int, locale: Literal["ru", "en", "uk"] | None = None) -> types.UserProfile:
        """
        Парсит страницу пользователя.

        :param user_id: ID пользователя.
        :type user_id: :obj:`int`

        :return: объект профиля пользователя.
        :rtype: :class:`FunPayAPI.types.UserProfile`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        if not locale:
            locale = self.__profile_parse_locale
        response = self.method("get", f"users/{user_id}/", {"accept": "*/*"}, {}, raise_not_200=True, locale=locale)
        if locale:
            self.locale = self.__default_locale
        html_response = response.content.decode()
        parser = BeautifulSoup(html_response, "lxml")

        username = parser.find("div", {"class": "user-link-name"})
        if not username:
            self.__raise_auth_error(exceptions.UnauthorizedError(response))

        self.__update_csrf_token(parser)

        username = parser.find("span", {"class": "mr4"}).text
        user_status = parser.find("span", {"class": "media-user-status"})
        user_status = user_status.text if user_status else ""
        avatar_link = parser.find("div", {"class": "avatar-photo"}).get("style").split("(")[1].split(")")[0]
        avatar_link = avatar_link if avatar_link.startswith("https") else f"https://funpay.com{avatar_link}"
        banned = bool(parser.find("span", {"class": "label label-danger"}))
        user_obj = types.UserProfile(user_id, username, avatar_link, "Онлайн" in user_status or "Online" in user_status,
                                     banned, html_response)

        subcategories_divs = parser.find_all("div", {"class": "offer-list-title-container"})

        if not subcategories_divs:
            return user_obj

        for i in subcategories_divs:
            subcategory_link = i.find("h3").find("a").get("href")
            subcategory_id = int(subcategory_link.split("/")[-2])
            subcategory_type = types.SubCategoryTypes.CURRENCY if "chips" in subcategory_link else \
                types.SubCategoryTypes.COMMON
            subcategory_obj = self.get_subcategory(subcategory_type, subcategory_id)
            if not subcategory_obj:
                continue

            offers = i.parent.find_all("a", {"class": "tc-item"})
            currency = None
            for j in offers:
                offer_id = j["href"].split("id=")[1]
                description = j.find("div", {"class": "tc-desc-text"})
                description = description.text if description else None
                server = j.find("div", class_="tc-server")
                server = server.text if server else None
                side = j.find("div", class_="tc-side")
                side = side.text if side else None
                auto = j.find("i", class_="auto-dlv-icon") is not None
                tc_price = j.find("div", {"class": "tc-price"})
                tc_amount = j.find("div", class_="tc-amount")
                amount = tc_amount.text.replace(" ", "") if tc_amount else None
                amount = int(amount) if amount and amount.isdigit() else None
                if subcategory_obj.type is types.SubCategoryTypes.COMMON:
                    price = float(tc_price["data-s"])
                else:
                    price = float(tc_price.find("div").text.rsplit(maxsplit=1)[0].replace(" ", ""))
                if currency is None:
                    currency = parse_currency(tc_price.find("span", class_="unit").text)
                    if self.currency != currency:
                        self.currency = currency
                lot_obj = types.LotShortcut(offer_id, server, side, description, amount, price, currency,
                                            subcategory_obj,
                                            None, auto,
                                            None, None, str(j))
                user_obj.add_lot(lot_obj)
        return user_obj

    def get_chat(self, chat_id: int, with_history: bool = True,
                 locale: Literal["ru", "en", "uk"] | None = None) -> types.Chat:
        """
        Получает информацию о личном чате.

        :param chat_id: ID чата.
        :type chat_id: :obj:`int`

        :param with_history: получать ли историю сообщений?.
        :type with_history: :obj:`bool`

        :return: объект чата.
        :rtype: :class:`FunPayAPI.types.Chat`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        if not locale:
            locale = self.__chat_parse_locale
        response = self.method("get", f"chat/?node={chat_id}", {"accept": "*/*"}, {}, raise_not_200=True, locale=locale)
        if locale:
            self.locale = self.__default_locale
        html_response = response.content.decode()
        parser = BeautifulSoup(html_response, "lxml")
        if (name := parser.find("div", {"class": "chat-header"}).find("div", {"class": "media-user-name"}).find(
                "a").text) in ("Чат", "Chat"):
            raise Exception("chat not found")  # todo

        self.__update_csrf_token(parser)

        if not (chat_panel := parser.find("div", {"class": "param-item chat-panel"})):
            text, link = None, None
        else:
            a = chat_panel.find("a")
            text, link = a.text, a["href"]
        if with_history:
            history = self.get_chats_histories({chat_id: name}).get(chat_id, [])
        else:
            history = []
        return types.Chat(chat_id, name, link, text, html_response, history)

    def get_order_shortcut(self, order_id: str) -> types.OrderShortcut:
        """
        Получает краткую информацию о заказе. РАБОТАЕТ ТОЛЬКО ДЛЯ ПРОДАЖ.

        :param order_id: ID заказа.
        :type order_id: :obj:`str`

        :return: объекст заказа.
        :rtype: :class:`FunPayAPI.types.OrderShortcut`
        """
        # todo взаимодействие с покупками
        if self.runner.saved_orders is not None:
            return self.get_sales(id=order_id)[1][0]
        return self.runner.saved_orders.get(order_id, self.get_sales(id=order_id)[1][0])

    def get_orders_by_ids(self, *order_ids: str, include_details: bool = True,
                           include_users: bool = True,
                           include_review: bool = True,
                           locale: Literal["ru", "en", "uk"] | None = None) -> dict[str, FunPayAPI.types.Order]:

        if not 1 <= len(order_ids) <= self.ORDERS_BATCH_SIZE:
            raise ValueError(f"order_ids must contain 1–{self.ORDERS_BATCH_SIZE} items")

        include = []
        if include_details:
            include.append("details")
        if include_users:
            include.append("users")
        if include_review:
            include.append("review")

        headers = {
            "Content-Type": "application/json"
        }
        locale = locale or self.__order_parse_locale or self.locale or "ru"

        headers["Accept-Language"] = locale

        payload = {
            "order_uids": list(order_ids),
            "include": include
        }

        r = self.method("post", "https://funpay.com/api/orders/get", headers=headers,
                    payload=json.dumps(payload), raise_not_200=True)
        data = self.__get_api_data(r)
        orders = {}
        for order_id, order_data in data.items():
            try:
                orders[order_id] = self.__parse_order(order_data, locale)
            except Exception:
                # один неразобранный заказ не должен лишать остальных (и останавливать ленту событий)
                logger.error(f"Не удалось разобрать заказ {order_id}.")  # locale
                logger.debug("TRACEBACK", exc_info=True)
        return orders


    def get_events(self, after: str | None = None) -> types.EventsPage:
        """
        Получает страницу ленты событий аккаунта через `GET /api/events/get`.

        Не нужно вызывать по таймеру: о новых событиях сообщает объект `events` в ответе runner/
        (см. :meth:`FunPayAPI.updater.runner.Runner.enable_events_feed`).

        :param after: сохраненный курсор (`next_cursor` прошлой страницы). None - только если курсора еще нет:
            в этом случае страница пустая, а `next_cursor` указывает на текущий конец ленты.
        :type after: :obj:`str` or :obj:`None`, опционально

        :return: страница ленты событий.
        :rtype: :class:`FunPayAPI.types.EventsPage`
        """
        url = "api/events/get"
        if after is not None:
            url += f"?after={quote(after, safe='')}"
        response = self.method("get", url, {"accept": "application/json"}, {}, raise_not_200=True)
        data = self.__get_api_data(response)
        events = []
        for i in data["events"]:
            order = i.get("order") or {}
            created_at = datetime.fromisoformat(i["created_at"].replace("Z", "+00:00"))
            events.append(types.FeedEvent(i["cursor"], i["type"], created_at,
                                          order.get("order_uid"), order.get("role")))
        return types.EventsPage(events, data["next_cursor"], data["has_more"], data["cursor_expired"])

    def get_order(self, order_id: str, include_details: bool = True,
                  include_users: bool = True,
                  include_review: bool = True,
                  locale: Literal["ru", "en", "uk"] | None = None) -> types.Order:
        """
        Получает полную информацию о заказе.

        :param order_id: ID заказа.
        :type order_id: :obj:`str`

        :return: объекст заказа.
        :rtype: :class:`FunPayAPI.types.Order`
        """
        return self.get_orders_by_ids(order_id, include_users=include_users,
                               include_details=include_details, include_review=include_review, locale=locale)[order_id]

    def get_sales(self, start_from: str | None = None, include_paid: bool = True, include_closed: bool = True,
                  include_refunded: bool = True, exclude_ids: list[str] | None = None,
                  id: Optional[str] = None, buyer: Optional[str] = None,
                  state: Optional[Literal["closed", "paid", "refunded"]] = None, game: Optional[int] = None,
                  section: Optional[str] = None, server: Optional[int] = None,
                  side: Optional[int] = None, locale: Literal["ru", "en", "uk"] | None = None,
                  subcategories: dict[str, tuple[types.SubCategoryTypes, int]] | None = None, **more_filters) -> \
            tuple[str | None, list[types.OrderShortcut], Literal["ru", "en", "uk"],
            dict[str, types.SubCategory]]:
        """
        Получает и парсит список заказов со страницы https://funpay.com/orders/trade

        :param start_from: ID заказа, с которого начать список (ID заказа должен быть без '#'!).
        :type start_from: :obj:`str`

        :param include_paid: включить ли в список заказы, ожидающие выполнения?
        :type include_paid: :obj:`bool`, опционально

        :param include_closed: включить ли в список закрытые заказы?
        :type include_closed: :obj:`bool`, опционально

        :param include_refunded: включить ли в список заказы, за которые запрошен возврат средств?
        :type include_refunded: :obj:`bool`, опционально

        :param exclude_ids: исключить заказы с ID из списка (ID заказа должен быть без '#'!).
        :type exclude_ids: :obj:`list` of :obj:`str`, опционально

        :param id: ID заказа.
        :type id: :obj:`str`, опционально

        :param buyer: никнейм покупателя.
        :type buyer: :obj:`str`, опционально

        :param state: статус заказа.
        :type: :obj:`str` `paid`, `closed` or `refunded`, опционально

        :param game: ID игры.
        :type game: :obj:`int`, опционально

        :param section: ID категории в формате `<тип лота>-<ID категории>`.\n
            Типы лотов:\n
            * `lot` - стандартный лот (например: `lot-256`)\n
            * `chip` - игровая валюта (например: `chip-4471`)\n
        :type section: :obj:`str`, опционально

        :param server: ID сервера.
        :type server: :obj:`int`, опционально

        :param side: ID стороны (платформы).
        :type side: :obj:`int`, опционально.

        :param more_filters: доп. фильтры.

		:return: (
				ID следующего заказа (для start_from),
				список заказов,
				язык ("ru", "en" или "uk"),
				словарь подкатегорий (для subcategories)
		)
		:rtype: :obj:`tuple` (
				:obj:`str` or :obj:`None`,
				:obj:`list` of :class:`FunPayAPI.types.OrderShortcut`,
				:obj:`str`,
				:obj:`dict` of :obj:`str` to :class:`FunPayAPI.types.SubCategory`
		)
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        exclude_ids = exclude_ids or []
        _subcategories = more_filters.pop("sudcategories", None)
        subcategories = subcategories or _subcategories
        filters = {"id": id, "buyer": buyer, "state": state, "game": game, "section": section, "server": server,
                   "side": side}
        filters = {name: filters[name] for name in filters if filters[name]}
        filters.update(more_filters)

        link = "https://funpay.com/orders/trade?"
        for name in filters:
            link += f"{name}={filters[name]}&"
        link = link[:-1]

        if start_from:
            filters["continue"] = start_from

        locale = locale or self.__profile_parse_locale
        response = self.method("post" if start_from else "get", link, {}, filters, raise_not_200=True, locale=locale)
        if not start_from:
            self.locale = self.__default_locale
        html_response = response.content.decode()

        parser = BeautifulSoup(html_response, "lxml")

        if not start_from:
            username = parser.find("div", {"class": "user-link-name"})
            if not username:
                self.__raise_auth_error(exceptions.UnauthorizedError(response))

            header = parser.select_one("h1.page-header.page-header-no-hr")
            header_text = " ".join(header.stripped_strings).lower() if header else ""
            if not header_text.startswith(("мої продажі", "мои продажи", "my sales")):
                self.__raise_auth_error(exceptions.UnauthorizedError(response))

        next_order_id = parser.find("input", {"type": "hidden", "name": "continue"})
        next_order_id = next_order_id.get("value") if next_order_id else None

        order_divs = parser.find_all("a", {"class": "tc-item"})
        if not start_from:
            subcategories = dict()
            app_data = json.loads(parser.find("body").get("data-app-data"))
            locale = app_data.get("locale")
            self.csrf_token = app_data.get("csrf-token") or self.csrf_token
            games_options = parser.find("select", attrs={"name": "game"})
            if games_options:
                games_options = games_options.find_all(lambda x: x.name == "option" and x.get("value"))
                for game_option in games_options:
                    game_name = game_option.text
                    raw_sections = game_option.get("data-options") or game_option.get("data-data")
                    if not raw_sections:
                        continue
                    try:
                        sections_list = json.loads(raw_sections)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(sections_list, dict):
                        sections_list = list(sections_list.items())
                    for item in sections_list:
                        try:
                            key, section_name = item[0], item[1]
                            section_type, section_id = key.split("-")
                            section_type = types.SubCategoryTypes.COMMON if section_type == "lot" else types.SubCategoryTypes.CURRENCY
                            section_id = int(section_id)
                            subcategories[f"{game_name}, {section_name}"] = self.get_subcategory(section_type, section_id)
                        except (ValueError, TypeError, IndexError):
                            continue
            else:
                subcategories = None
        if not order_divs:
            return None, [], locale, subcategories

        sales = []
        for div in order_divs:
            classname = div.get("class")
            if "warning" in classname:
                if not include_refunded:
                    continue
                order_status = types.OrderStatuses.REFUNDED
            elif "info" in classname:
                if not include_paid:
                    continue
                order_status = types.OrderStatuses.PAID
            else:
                if not include_closed:
                    continue
                order_status = types.OrderStatuses.CLOSED

            order_id = div.find("div", {"class": "tc-order"}).text[1:]
            if order_id in exclude_ids:
                continue

            description = div.find("div", {"class": "order-desc"}).find("div").text
            tc_price = div.find("div", {"class": "tc-price"}).text
            price, currency = tc_price.rsplit(maxsplit=1)
            price = float(price.replace(" ", ""))
            currency = parse_currency(currency)

            buyer_div = div.find("div", {"class": "media-user-name"}).find("span")
            buyer_username = buyer_div.text
            buyer_id = int(buyer_div.get("data-href")[:-1].split("/users/")[1])
            subcategory_name = div.find("div", {"class": "text-muted"}).text
            subcategory = None
            if subcategories:
                subcategory = subcategories.get(subcategory_name)

            order_date_text = div.find("div", {"class": "tc-date-time"}).text
            order_date = utils.parse_funpay_datetime(order_date_text)
            id1, id2 = sorted([buyer_id, self.id])
            chat_id = f"users-{id1}-{id2}"
            order_obj = types.OrderShortcut(order_id, description, price, currency, buyer_username, buyer_id, chat_id,
                                            order_status, order_date, subcategory_name, subcategory, str(div))
            sales.append(order_obj)

        return next_order_id, sales, locale, subcategories

    def get_sells(self, start_from: str | None = None, include_paid: bool = True, include_closed: bool = True,
                  include_refunded: bool = True, exclude_ids: list[str] | None = None,
                  id: Optional[str] = None, buyer: Optional[str] = None,
                  state: Optional[Literal["closed", "paid", "refunded"]] = None, game: Optional[int] = None,
                  section: Optional[str] = None, server: Optional[int] = None,
                  side: Optional[int] = None, **more_filters) -> tuple[str | None, list[types.OrderShortcut]]:
        """Эта функция вскоре будет удалена. Используйте Account.get_sales()."""
        start_from, orders, loc, subcs = self.get_sales(start_from, include_paid, include_closed, include_refunded,
                                                        exclude_ids, id, buyer, state, game, section, server,
                                                        side, None, None, **more_filters)
        return start_from, orders

    def add_chats(self, chats: list[types.ChatShortcut]):
        """
        Сохраняет чаты.

        :param chats: объекты чатов.
        :type chats: :obj:`list` of :class:`FunPayAPI.types.ChatShortcut`
        """
        for i in chats:
            # data-name есть не в каждом виджете - не теряем уже известное имя чата
            if not i.node_name and (old := self.__saved_chats.get(i.id)) and old.node_name:
                i.node_name = old.node_name
                i.interlocutor_id = i.interlocutor_id or old.interlocutor_id
            self.__saved_chats[i.id] = i
            if i.node_name:
                self.__saved_chats_by_node_name[i.node_name] = i

    def request_chats(self) -> list[types.ChatShortcut]:
        """
        Запрашивает чаты и парсит их.

        :return: объекты чатов (не больше 50).
        :rtype: :obj:`list` of :class:`FunPayAPI.types.ChatShortcut`
        """

        response = self.abuse_runner(last_msg_event_tag="")
        json_response = response.json()

        msgs = ""
        for obj in json_response["objects"]:
            if obj.get("type") != "chat_bookmarks":
                continue
            msgs = obj["data"]["html"]
        if not msgs:
            return []

        parser = BeautifulSoup(msgs, "lxml")
        chats = parser.find_all("a", {"class": "contact-item"})
        chats_objs = []

        for msg in chats:
            chat_id = int(msg["data-id"])
            # Если чат удален админами - скип (аналогично runner.py: parse_chat_updates).
            if not (last_msg_text := msg.find("div", {"class": "contact-item-message"})):
                continue
            last_msg_text = last_msg_text.text
            unread = True if "unread" in msg.get("class") else False
            chat_with = msg.find("div", {"class": "media-user-name"}).text
            node_msg_id = int(msg.get('data-node-msg'))
            user_msg_id = int(msg.get('data-user-msg'))
            by_bot = False
            by_vertex = False
            is_image = last_msg_text in ("Изображение", "Зображення", "Image")
            if last_msg_text.startswith(self.bot_character):
                last_msg_text = last_msg_text[1:]
                by_bot = True
            elif last_msg_text.startswith(self.old_bot_character):
                last_msg_text = last_msg_text[1:]
                by_vertex = True

            last_msg_text = strip_invisible_suffix(last_msg_text)

            node_name = msg.get("data-name")
            chat_obj = types.ChatShortcut(chat_id, chat_with, last_msg_text, node_msg_id, user_msg_id, unread, str(msg),
                                          node_name=node_name,
                                          interlocutor_id=utils.interlocutor_id_from_node_name(node_name, self.id))
            if not is_image:
                chat_obj.last_by_bot = by_bot
                chat_obj.last_by_vertex = by_vertex

            chats_objs.append(chat_obj)
        return chats_objs

    def get_chats(self, update: bool = False) -> dict[int, types.ChatShortcut]:
        """
        Возвращает словарь с сохраненными чатами ({id: types.ChatShortcut})

        :param update: обновлять ли предварительно список чатов с помощью доп. запроса?
        :type update: :obj:`bool`, опционально

        :return: словарь с сохраненными чатами.
        :rtype: :obj:`dict` {:obj:`int`: :class:`FunPayAPi.types.ChatShortcut`}
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        if update:
            chats = self.request_chats()
            self.add_chats(chats)
        return self.__saved_chats

    def get_chat_by_name(self, name: str, make_request: bool = False) -> types.ChatShortcut | None:
        """
        Возвращает чат по его названию (если он сохранен).

        :param name: название чата.
        :type name: :obj:`str`

        :param make_request: обновить ли сохраненные чаты, если чат не был найден?
        :type make_request: :obj:`bool`, опционально

        :return: объект чата или :obj:`None`, если чат не был найден.
        :rtype: :class:`FunPayAPI.types.ChatShortcut` or :obj:`None`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        for i in self.__saved_chats:
            if self.__saved_chats[i].name == name:
                return self.__saved_chats[i]

        if make_request:
            self.add_chats(self.request_chats())
            return self.get_chat_by_name(name)
        else:
            return None

    def get_chat_by_id(self, chat_id: int, make_request: bool = False) -> types.ChatShortcut | None:
        """
        Возвращает личный чат по его ID (если он сохранен).

        :param chat_id: ID чата.
        :type chat_id: :obj:`int`

        :param make_request: обновить ли сохраненные чаты, если чат не был найден?
        :type make_request: :obj:`bool`, опционально

        :return: объект чата или :obj:`None`, если чат не был найден.
        :rtype: :class:`FunPayAPI.types.ChatShortcut` or :obj:`None`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        if not make_request or chat_id in self.__saved_chats:
            return self.__saved_chats.get(chat_id)

        self.add_chats(self.request_chats())
        return self.get_chat_by_id(chat_id)

    def calc(self, subcategory_type: enums.SubCategoryTypes, subcategory_id: int | None = None,
             game_id: int | None = None, price: int | float = 1000):
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()

        if subcategory_type == types.SubCategoryTypes.COMMON:
            key = "nodeId"
            type_ = "lots"
            value = subcategory_id
        else:
            key = "game"
            type_ = "chips"
            value = game_id

        assert value is not None

        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest"
        }

        r = self.method("post", f"{type_}/calc", headers, {key: value, "price": price},
                        raise_not_200=True)
        json_resp = r.json()
        if (error := json_resp.get("error")):
            raise Exception(f"Произошел бабах, не нашелся ответ: {error}")  # todo
        methods = []
        for method in json_resp.get("methods"):
            methods.append(PaymentMethod(method.get("name"), float(method["price"].replace(" ", "")),
                                         parse_currency(method.get("unit")), method.get("sort")))
        if "minPrice" in json_resp:
            min_price, min_price_currency = json_resp["minPrice"].rsplit(" ", maxsplit=1)
            min_price = float(min_price.replace(" ", ""))
            min_price_currency = parse_currency(min_price_currency)
        else:
            min_price, min_price_currency = None, FunPayAPI.types.Currency.UNKNOWN
        return CalcResult(subcategory_type, subcategory_id, methods, price, min_price, min_price_currency,
                          self.currency)

    def get_lot_fields(self, lot_id: int = 0, node_id: int | None = None) -> types.LotFields:
        """
        Получает все поля лота.

        :param lot_id: ID лота.
        :type lot_id: :obj:`int`

        :param node_id: ID подкатегории.
        :type node_id: :obj:`int`

        :return: объект с полями лота.
        :rtype: :class:`FunPayAPI.types.LotFields`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        headers = {}
        tail = (f"offer={lot_id}" if lot_id else "") + (f"&node={node_id}" if node_id else "")
        tail = tail.lstrip("&")
        response = self.method("get", f"lots/offerEdit?{tail}", headers, {}, raise_not_200=True)

        html_response = response.content.decode()
        bs = BeautifulSoup(html_response, "lxml")
        error_message = bs.find("p", class_="lead")
        if error_message:
            raise exceptions.LotParsingError(response, error_message.text, lot_id)
        bs = bs.find("form", class_="form-offer-editor")
        result = {}
        result.update(
            {field["name"]: field.get("value") or "" for field in bs.find_all("input")})
        result.update({field["name"]: field.text or "" for field in bs.find_all("textarea")})
        result.update({
            field["name"]: field.find("option", selected=True)["value"]
            for field in bs.find_all("select") if
            "hidden" not in field.find_parent(class_="form-group").get("class", [])
        })
        result.update({field["name"]: "on" for field in bs.find_all("input", {"type": "checkbox"}, checked=True)})
        subcategory = self.get_subcategory(enums.SubCategoryTypes.COMMON, int(result.get("node_id", 0)))
        self.csrf_token = result.get("csrf_token") or self.csrf_token
        currency = utils.parse_currency(bs.find("span", class_="form-control-feedback").text)
        if self.currency != currency:
            self.currency = currency
        bs_buyer_prices = bs.find("table", class_="table-buyers-prices").find_all("tr")
        payment_methods = []
        for i, pm in enumerate(bs_buyer_prices):
            pm_price, pm_currency = pm.find("td").text.rsplit(maxsplit=1)
            pm_price = float(pm_price.replace(" ", ""))
            pm_currency = parse_currency(pm_currency)
            payment_methods.append(PaymentMethod(pm.find("th").text, pm_price, pm_currency, i))
        calc_result = CalcResult(types.SubCategoryTypes.COMMON, subcategory.id, payment_methods,
                                 float(result["price"]), None, types.Currency.UNKNOWN, currency)
        db_amount = json.loads(html.unescape(bs.get("data-offer"))).get("amount")
        return types.LotFields(lot_id, result, subcategory, currency, calc_result, db_amount)

    def get_chip_fields(self, subcategory_id: int) -> types.ChipFields:
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        headers = {}
        response = self.method("get", f"chips/{subcategory_id}/trade", headers, {}, raise_not_200=True)

        html_response = response.content.decode()
        bs = BeautifulSoup(html_response, "lxml")
        result = {field["name"]: field.get("value") or "" for field in bs.find_all("input") if field["name"] != "query"}
        result.update({field["name"]: "on" for field in bs.find_all("input", {"type": "checkbox"}, checked=True)})
        return types.ChipFields(self.id, subcategory_id, result)

    def save_offer(self, offer_fields: types.LotFields | types.ChipFields,
                   locale: Literal["ru", "en", "uk"] | None = None):
        """
        Сохраняет лот на FunPay.

        :param offer_fields: объект с полями лота.
        :type offer_fields: :class:`FunPayAPI.types.LotFields`
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
        }
        offer_fields.csrf_token = self.csrf_token
        fields = offer_fields.renew_fields().fields

        if isinstance(offer_fields, types.LotFields):
            id_ = offer_fields.lot_id
            api_method = "lots/offerSave"
        else:
            id_ = offer_fields.subcategory_id
            api_method = "chips/saveOffers"

        response = self.method("post", api_method, headers, fields, raise_not_200=True, locale=locale)
        json_response = response.json()
        errors_dict = {}
        if (errors := json_response.get("errors")) or json_response.get("error"):
            if errors:
                for k, v in errors:
                    errors_dict.update({k: v})

            raise exceptions.LotSavingError(response, json_response.get("error"), id_, errors_dict)

    def save_chip(self, chip_fields: types.ChipFields, locale: Literal["ru", "en", "uk"] | None = None):
        self.save_offer(chip_fields, locale)

    def save_lot(self, lot_fields: types.LotFields, locale: Literal["ru", "en", "uk"] | None = None):
        self.save_offer(lot_fields, locale)

    def delete_lot(self, lot_id: int) -> None:
        """
        Удаляет лот.

        :param lot_id: ID лота.
        :type lot_id: :obj:`int`
        """
        self.save_lot(types.LotFields(lot_id, {"csrf_token": self.csrf_token, "offer_id": lot_id, "deleted": "1"}))

    def get_exchange_rate(self, currency: types.Currency) -> tuple[float, types.Currency]:
        """
        Получает курс обмена текущей валюты аккаунта на переданную, обновляет валюту аккаунта.
        Возвращает X, где X <currency> = 1 <валюта аккаунта> и текущую валюту аккаунта.

        :param currency: Валюта, на которую нужно получить курс обмена.
        :type currency: :obj:`types.Currency`
        
        :return: Кортеж, содержащий коэффициент обмена и текущую валюту аккаунта.
        :rtype: :obj:`tuple[float, types.Currency]`
        """
        r = self.method("post", "https://funpay.com/account/switchCurrency",
                        {"accept": "*/*", "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                         "x-requested-with": "XMLHttpRequest"},
                        {"cy": currency.code, "csrf_token": self.csrf_token, "confirmed": "false"},
                        raise_not_200=True)
        b = json.loads(r.text)
        if "url" in b and not b["url"]:
            self.currency = currency
            return 1, currency
        else:
            s = BeautifulSoup(b["modal"], "lxml").find("p", class_="lead").text.replace("\xa0", " ")
            match = RegularExpressions().EXCHANGE_RATE.fullmatch(s)
            assert match is not None
            swipe_to = match.group(2)
            assert swipe_to.lower() == currency.code
            price1 = float(match.group(4))
            currency1 = parse_currency(match.group(5))
            price2 = float(match.group(7))
            currency2 = parse_currency(match.group(8))
            now_currency = ({currency1, currency2} - {currency, }).pop()
            self.currency = now_currency
            if now_currency == currency1:
                return price2 / price1, now_currency
            else:
                return price1 / price2, now_currency

    def get_buyer_viewing(self, buyer_id: int) -> types.BuyerViewing:
        return (self.get_buyers_viewing(buyer_id).get(buyer_id)
                or types.BuyerViewing(buyer_id, None, None, None, None))

    def get_buyers_viewing(self, *ids) -> dict[int, types.BuyerViewing]:
        json_result = self.abuse_runner(buyer_viewing_ids=list(ids)).json()
        # ID в ответе сравниваем как строки
        objects = {str(obj["id"]): obj for obj in json_result["objects"] if obj.get("type") == "c-p-u"}
        result = {}
        for i in ids:
            if (obj := objects.get(str(i))) is not None:
                result[i] = self.__process_buyer_viewing(obj)
                continue
            # объекта нет в ответе - тег совпал, FunPay не прислал данные: используем сохраненные
            # (если их нет - ID в результат не попадает, как и раньше)
            with self.__buyers_viewing_lock:
                cached = self.__buyers_viewing.get(int(i))
            if cached is not None:
                result[i] = cached
        return result

    def __process_buyer_viewing(self, obj: dict) -> types.BuyerViewing:
        """
        Разбирает объект c-p-u из ответа runner'а и запоминает результат, чтобы в следующем запросе передать
        актуальный тег. Если данные не изменились с прошлого запроса (FunPay не прислал data при совпадающем теге),
        возвращает сохраненный результат.
        """
        buyer_id = int(obj["id"])
        with self.__buyers_viewing_lock:
            cached = self.__buyers_viewing.get(buyer_id)
            if not obj.get("data") and cached is not None and cached.tag and obj.get("tag") == cached.tag:
                self.__buyers_viewing.move_to_end(buyer_id)
                return cached
        result = self.__parse_buyer_viewing(obj)
        with self.__buyers_viewing_lock:
            self.__buyers_viewing[buyer_id] = result
            self.__buyers_viewing.move_to_end(buyer_id)
            while len(self.__buyers_viewing) > self.BUYERS_VIEWING_CACHE_SIZE:
                self.__buyers_viewing.popitem(last=False)
        return result

    def get_wallets(self) -> list[types.Wallet]:
        """Получение сохраненных кошельков."""
        response = self.method("get", "account/wallets", {}, {}, raise_not_200=True)
        bs = BeautifulSoup(response.content.decode(), "lxml")
        bs = bs.find("form", class_="details-editor")
        result = []
        for el in bs.find_all("div", class_="form-group"):
            data_n = int(el.get("data-n"))
            detail_id = int(el.find("input", {"name": f"details[{data_n}][detail_id]"})["value"])
            if not detail_id:
                continue
            is_masked = bool(int(el.find("input", {"name": f"details[{data_n}][is_masked]"})["value"]))
            data = el.find("input", {"name": f"details[{data_n}][data]"})["value"]
            type_id = el.find("select", {"name": f"details[{data_n}][type_id]"}).find("option", selected=True)
            result.append(types.Wallet(type_id["value"], data, data_n, detail_id, is_masked, type_id.text))
        return result

    def save_wallets(self, wallets: list[types.Wallet]):
        """Сохранение кошельков."""
        payload = {"csrf_token": self.csrf_token, "cat_id": "wallets"}
        max_n = max([i.data_n for i in wallets if i.data_n is not None], default=-1) + 1

        for wallet in wallets:
            if wallet.data_n is None:
                i = max_n
                max_n += 1
            else:
                i = wallet.data_n
            payload.update({f"details[{i}][detail_id]": wallet.detail_id or 0,
                            f"details[{i}][is_masked]": int(wallet.is_masked)})
            if not wallet.is_masked:
                payload[f"details[{i}][type_id]"] = wallet.type_id
                payload[f"details[{i}][data]"] =  wallet.data

        payload.update({f"details[{max_n}][detail_id]": 0,
                        f"details[{max_n}][is_masked]": 0,
                        f"details[{max_n}][type_id]": "",
                        f"details[{max_n}][data]": ""})
        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
        }
        r = self.method("post", "account/details", headers, payload, raise_not_200=True)
        if r.json().get("error"):
            raise Exception(r.json().get("msg"))



    def get_category(self, category_id: int) -> types.Category | None:
        """
        Возвращает объект категории (игры).

        :param category_id: ID категории (игры).
        :type category_id: :obj:`int`

        :return: объект категории (игры) или :obj:`None`, если категория не была найдена.
        :rtype: :class:`FunPayAPI.types.Category` or :obj:`None`
        """
        return self.__sorted_categories.get(category_id)

    @property
    def categories(self) -> list[types.Category]:
        """
        Возвращает все категории (игры) FunPay (парсятся при первом выполнении метода :meth:`FunPayAPI.account.Account.get`).

        :return: все категории (игры) FunPay.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.Category`
        """
        return self.__categories

    def get_sorted_categories(self) -> dict[int, types.Category]:
        """
        Возвращает все категории (игры) FunPay в виде словаря {ID: категория}
        (парсятся при первом выполнении метода :meth:`FunPayAPI.account.Account.get`).

        :return: все категории (игры) FunPay в виде словаря {ID: категория}
        :rtype: :obj:`dict` {:obj:`int`: :class:`FunPayAPI.types.Category`}
        """
        return self.__sorted_categories

    def get_subcategory(self, subcategory_type: types.SubCategoryTypes,
                        subcategory_id: int) -> types.SubCategory | None:
        """
        Возвращает объект подкатегории.

        :param subcategory_type: тип подкатегории.
        :type subcategory_type: :class:`FunPayAPI.common.enums.SubCategoryTypes`

        :param subcategory_id: ID подкатегории.
        :type subcategory_id: :obj:`int`

        :return: объект подкатегории или :obj:`None`, если подкатегория не была найдена.
        :rtype: :class:`FunPayAPI.types.SubCategory` or :obj:`None`
        """
        return self.__sorted_subcategories[subcategory_type].get(subcategory_id)

    @property
    def subcategories(self) -> list[types.SubCategory]:
        """
        Возвращает все подкатегории FunPay (парсятся при первом выполнении метода Account.get).

        :return: все подкатегории FunPay.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.SubCategory`
        """
        return self.__subcategories

    def get_sorted_subcategories(self) -> dict[types.SubCategoryTypes, dict[int, types.SubCategory]]:
        """
        Возвращает все подкатегории FunPay в виде словаря {тип подкатегории: {ID: подкатегория}}
        (парсятся при первом выполнении метода Account.get).

        :return: все подкатегории FunPay в виде словаря {тип подкатегории: {ID: подкатегория}}
        :rtype: :obj:`dict` {:class:`FunPayAPI.common.enums.SubCategoryTypes`: :obj:`dict` {:obj:`int` :class:`FunPayAPI.types.SubCategory`}}
        """
        return self.__sorted_subcategories

    def logout(self) -> None:
        """
        Выходит с аккаунта FunPay (сбрасывает golden_key).
        """
        if not self.is_initiated:
            raise exceptions.AccountNotInitiatedError()
        self.method("get", self._logout_link, {"accept": "*/*"}, {}, raise_not_200=True)

    @property
    def is_anonymous(self) -> bool:
        """
        Неавторизованный ли аккаунт (создан без golden_key)?
        Такой аккаунт может выполнять только запросы к публичным страницам.
        """
        return not self.golden_key

    @property
    def is_initiated(self) -> bool:
        """
        Инициализирован ли класс :class:`FunPayAPI.account.Account` с помощью метода :meth:`FunPayAPI.account.Account.get`?

        :return: :obj:`True`, если да, :obj:`False`, если нет.
        :rtype: :obj:`bool`
        """
        return self.__initiated

    def __update_catalog(self):
        """
        Загружает каталог игр и разделов, если он еще не загружен или устарел (см. :attr:`CATALOG_UPDATE_INTERVAL`).
        Потокобезопасно: при одновременных вызовах каталог загружается один раз.
        """
        with self.__catalog_lock:
            if time.time() - self.__catalog_update_time > self.CATALOG_UPDATE_INTERVAL:
                self.__setup_categories()

    def __setup_categories(self):
        """
        Загружает каталог игр и разделов через `GET /api/catalog/get` и добавляет их в свойства класса.
        Новые игры и разделы добавляются, у существующих обновляются название и позиция,
        исчезнувшие из каталога остаются (чтобы не ломать ссылки на уже созданные объекты).
        """
        locale = self.__subcategories_parse_locale or self.__locale or "ru"
        response = self.method("get", "api/catalog/get", {"accept": "application/json", "Accept-Language": locale},
                               {}, raise_not_200=True)
        data = self.__get_api_data(response)
        section_types = {"lot": types.SubCategoryTypes.COMMON, "chip": types.SubCategoryTypes.CURRENCY}

        game_position = 0
        subcategory_position = 0
        for game in data["games"]:
            gid = game["game_id"]
            gname = game["name"]
            category = self.__sorted_categories.get(gid)
            if category is None:
                category = types.Category(gid, gname, position=game_position)
                self.__categories.append(category)
                self.__sorted_categories[gid] = category
            else:
                category.name = gname
                category.position = game_position
            game_position += 1

            for section in game.get("sections", []):
                stype = section_types.get(section.get("type_id"))
                if stype is None:  # неизвестный тип раздела
                    continue
                sid = section["local_id"]
                sname = section["name"]
                subcategory = self.__sorted_subcategories[stype].get(sid)
                if subcategory is None:
                    subcategory = types.SubCategory(sid, sname, stype, category, subcategory_position)
                    category.add_subcategory(subcategory)
                    self.__subcategories.append(subcategory)
                    self.__sorted_subcategories[stype][sid] = subcategory
                else:
                    subcategory.name = sname
                    subcategory.position = subcategory_position
                    subcategory.fullname = f"{sname} {subcategory.category.name}"
                subcategory_position += 1

        self.__catalog_update_time = time.time()

    def __parse_messages(self, json_messages: dict, chat_id: int | str,
                         interlocutor_id: Optional[int] = None, interlocutor_username: Optional[str] = None,
                         from_id: int = 0, is_private: bool | None = None, tag: str | None = None,
                         node_name: str | None = None) -> list[types.Message]:
        messages = []
        ids = {self.id: self.username, 0: "FunPay"}
        badges = {}
        mb_chat_is_private = (is_private or interlocutor_id or interlocutor_username
                              or (is_private is None and self.chat_id_private(chat_id)))
        if None not in (interlocutor_id, interlocutor_username):
            ids[interlocutor_id] = interlocutor_username

        for i in json_messages:
            if i["id"] < from_id:
                continue
            author_id = i["author"]
            parser = BeautifulSoup(i["html"].replace("<br>", "\n"), "lxml")

            # Если ник или бейдж написавшего неизвестен, но есть блок с данными об авторе сообщения
            if None in [ids.get(author_id), badges.get(author_id)] and (
                    author_div := parser.find("div", {"class": "media-user-name"})):
                if badges.get(author_id) is None:
                    badge = author_div.find("span", {"class": "chat-msg-author-label label label-success"})
                    badges[author_id] = badge.text if badge else 0
                if ids.get(author_id) is None:
                    author = author_div.find("a").text.strip()
                    ids[author_id] = author
                    if mb_chat_is_private:
                        if author_id == interlocutor_id and not interlocutor_username:
                            interlocutor_username = author
                        elif interlocutor_username == author and not interlocutor_id:
                            interlocutor_id = author_id

            by_bot = False
            by_vertex = False
            image_name = None
            if mb_chat_is_private and (image_tag := parser.find("a", {"class": "chat-img-link"})):
                image_name = image_tag.find("img")
                image_name = image_name.get('alt') if image_name else None
                image_link = image_tag.get("href")
                message_text = None
                # "Отправлено_с_помощью_бота_FunPay_Cardinal.png", "funpay_cardinal_image.png"
                if isinstance(image_name, str) and "funpay_cardinal" in image_name.lower():
                    by_bot = True
                elif image_name == "funpay_vertex_image.png":
                    by_vertex = True

            else:
                image_link = None
                if author_id == 0:
                    message_text = parser.find("div", role="alert").text.strip()
                else:
                    message_text = parser.find("div", {"class": "chat-msg-text"}).text

                message_text = strip_invisible_suffix(message_text)

                if message_text.startswith(self.__bot_character) or \
                        message_text.startswith(self.__old_bot_character) and author_id == self.id:
                    message_text = message_text[1:]
                    by_bot = True
                elif message_text.startswith(self.__old_bot_character):
                    message_text = message_text[1:]
                    by_vertex = True

            message_obj = types.Message(i["id"], message_text, chat_id, interlocutor_username, interlocutor_id,
                                        None, author_id, i["html"], image_link, image_name,
                                        determine_msg_type=False,
                                        tag=tag)
            message_obj.by_bot = by_bot
            message_obj.by_vertex = by_vertex
            message_obj.type = types.MessageTypes.NON_SYSTEM if author_id != 0 else message_obj.get_message_type()

            messages.append(message_obj)

        for i in messages:
            i.author = ids.get(i.author_id) or self.__admins.get(i.author_id, (None, None))[0]
            i.chat_name = interlocutor_username
            i.interlocutor_id = interlocutor_id
            i.node_name = node_name
            i.badge = badges.get(i.author_id) or self.__admins.get(i.author_id, (None, None))[1]
            parser = BeautifulSoup(i.html, "lxml")
            if i.badge:
                if i.author:
                    self.__admins[i.author_id] = (i.author, i.badge)
                i.is_employee = True
                if i.badge in ("поддержка", "підтримка", "support"):
                    i.is_support = True
                elif i.badge in ("модерация", "модерація", "moderation"):
                    i.is_moderation = True
                elif i.badge in ("арбитраж", "арбітраж", "arbitration"):
                    i.is_arbitration = True
            default_label = parser.find("div", {"class": "media-user-name"})
            default_label = default_label.find("span", {
                "class": "chat-msg-author-label label label-default"}) if default_label else None
            if default_label:
                if default_label.text in ("автовідповідь", "автоответ", "auto-reply"):
                    i.is_autoreply = True
            i.badge = default_label.text if (i.badge is None and default_label is not None) else i.badge
            if i.type != types.MessageTypes.NON_SYSTEM:
                users = parser.find_all('a', href=lambda href: href and '/users/' in href)
                if users:
                    i.initiator_username = users[0].text
                    i.initiator_id = int(users[0]["href"].split("/")[-2])
                    if i.type in (types.MessageTypes.ORDER_PURCHASED, types.MessageTypes.ORDER_CONFIRMED,
                                  types.MessageTypes.NEW_FEEDBACK,
                                  types.MessageTypes.FEEDBACK_CHANGED,
                                  types.MessageTypes.FEEDBACK_DELETED):
                        if i.initiator_id == self.id:
                            i.i_am_seller = False
                            i.i_am_buyer = True
                        else:
                            i.i_am_seller = True
                            i.i_am_buyer = False
                    elif i.type in (types.MessageTypes.NEW_FEEDBACK_ANSWER, types.MessageTypes.FEEDBACK_ANSWER_CHANGED,
                                    types.MessageTypes.FEEDBACK_ANSWER_DELETED, types.MessageTypes.REFUND):
                        if i.initiator_id == self.id:
                            i.i_am_seller = True
                            i.i_am_buyer = False
                        else:
                            i.i_am_seller = False
                            i.i_am_buyer = True
                    elif len(users) > 1:
                        last_user_id = int(users[-1]["href"].split("/")[-2])
                        if i.type == types.MessageTypes.ORDER_CONFIRMED_BY_ADMIN:
                            if last_user_id == self.id:
                                i.i_am_seller = True
                                i.i_am_buyer = False
                            else:
                                i.i_am_seller = False
                                i.i_am_buyer = True
                        elif i.type == types.MessageTypes.REFUND_BY_ADMIN:
                            if last_user_id == self.id:
                                i.i_am_seller = False
                                i.i_am_buyer = True
                            else:
                                i.i_am_seller = True
                                i.i_am_buyer = False

        return messages

    def __update_csrf_token(self, parser: BeautifulSoup):
        try:
            app_data = json.loads(parser.find("body").get("data-app-data"))
            self.csrf_token = app_data.get("csrf-token") or self.csrf_token
        except:
            logger.warning("Произошла ошибка при обновлении csrf.")
            logger.debug("TRACEBACK", exc_info=True)

    @staticmethod
    def __parse_buyer_viewing(json_buyer_viewing: dict) -> types.BuyerViewing:
        buyer_id = json_buyer_viewing.get("id")
        if not json_buyer_viewing["data"]:
            return types.BuyerViewing(buyer_id, None, None, None, None)

        tag = json_buyer_viewing["tag"]
        html = json_buyer_viewing["data"]["html"]
        if html:
            html = html["desktop"]
            element = BeautifulSoup(html, "lxml").find("a")
            link, text = element.get("href"), element.text
        else:
            html, link, text = None, None, None

        return types.BuyerViewing(buyer_id, link, text, tag, html)

    def __parse_order(self, order_data: dict, locale: Literal["ru", "en", "uk"]) -> types.Order:

        id_ = order_data["order_uid"]

        node_id = order_data["section"]["local_id"]
        subcategory_type = types.SubCategoryTypes.COMMON if order_data["section"]["type_id"] == "lot" else \
            types.SubCategoryTypes.CURRENCY
        subcategory = self.get_subcategory(subcategory_type, node_id)

        buyer = order_data["buyer"]
        seller = order_data["seller"]
        buyer_id, seller_id = buyer["user_id"], seller["user_id"]
        buyer_username, seller_username = buyer.get("name"), seller.get("name")

        currency = parse_currency(order_data["currency"])
        price = float(order_data["amount"])

        status_str = order_data["status"]
        status = {"unpaid": enums.OrderStatuses.UNPAID,
                  "paid": enums.OrderStatuses.PAID,
                  "closed": enums.OrderStatuses.CLOSED,
                  "refunded": enums.OrderStatuses.REFUNDED,
                  "partially_refunded": enums.OrderStatuses.PARTIALLY_REFUNDED
                  }.get(status_str, enums.OrderStatuses.UNKNOWN)

        chat_id = order_data["chat"]["node_name"]

        review = order_data.get("review")

        if review:
            text = review["text"]
            rating = review["rating"]
            reply = review["reply"]
            hidden = review["hidden"]
            if text or rating or reply:
                review = types.Review(rating, text, reply, False, "", hidden, id_, buyer_username,
                                      buyer_id, bool(text and text.endswith(self.bot_character)),
                                      bool(reply and reply.endswith(self.bot_character)))
            else:
                review = None

        type_data = order_data.get("type_data", {})
        amount = type_data.get("amount")
        if amount:
            amount = float(type_data["amount"])
            amount = int(amount) if int(amount) == amount else amount
        player = type_data.get("player") or None

        secrets = [i["value"] for i in type_data.get("secrets", [])]
        server = type_data.get("server")
        if server:
            server = types.Server(server["server_id"], server.get("name"))
        side = type_data.get("side")
        if side:
            side = types.Side(side["side_id"], side.get("name"))
        fields = {key: types.LotField(key, value["value"], value["name"], value["field_type_id"])
                  for key, value in type_data.get("fields", {}).items()}

        date = order_data.get("created_at")
        if date:
            # в списке продаж время указано по UTC+3
            date = datetime.fromisoformat(date.replace("Z", "+00:00"))
            date = date.astimezone(timezone(timedelta(hours=3))).replace(tzinfo=None)
        section_name = (type_data.get("node") or type_data.get("chip") or {}).get("name")
        subcategory_name = ", ".join(i for i in ((order_data.get("game") or {}).get("name"), section_name) if i)

        offer_id = type_data.get("offer_id")
        return types.Order(id_, status, subcategory, server, side,
                           fields, amount, price, currency, player, buyer_id, buyer_username,
                           seller_id, seller_username, chat_id, review, secrets, locale,
                           date, subcategory_name, order_data.get("description") or "", offer_id)

    @staticmethod
    def chat_id_private(chat_id: int | str):
        return isinstance(chat_id, int) or PRIVATE_CHAT_ID_RE.fullmatch(chat_id)

    @property
    def bot_character(self) -> str:
        return self.__bot_character

    @property
    def old_bot_character(self) -> str:
        return self.__old_bot_character

    @property
    def locale(self) -> Literal["ru", "en", "uk"] | None:
        return self.__locale

    @locale.setter
    def locale(self, new_locale: Literal["ru", "en", "uk"]):
        if self.__locale != new_locale and new_locale in ("ru", "en", "uk"):
            self.__set_locale = new_locale

    def normalize_url(self, api_method: str, locale: Literal["ru", "en", "uk"] | None = None) -> str:

        api_method = api_method.lstrip("/")
        if api_method.startswith("api/"):
            return f"https://funpay.com/{api_method}"
        if "funpay.com/api/" in api_method:
            return api_method

        api_method = "https://funpay.com/" if api_method == "https://funpay.com" else api_method
        url = api_method if api_method.startswith("https://funpay.com/") else "https://funpay.com/" + api_method
        locales = ("en", "uk")
        for loc in locales:
            url = url.replace(f"https://funpay.com/{loc}/", "https://funpay.com/", 1)
        if not locale:
            locale = self.locale
        if locale in locales:
            return url.replace(f"https://funpay.com/", f"https://funpay.com/{locale}/", 1)
        return url

    @staticmethod
    def is_funpay_api_method(api_method: str):
        if "funpay.com/api/" in api_method or api_method.startswith("api/"):
            return True
        return False
