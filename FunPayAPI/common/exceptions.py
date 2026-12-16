"""
В данном модуле описаны все кастомные исключения, используемые в пакете FunPayAPI.
"""
from __future__ import annotations

import requests
from .. import types


class AccountNotInitiatedError(Exception):
    """
    Исключение, которое возбуждается, если предпринята попытка вызвать метод класса :class:`FunPayAPI.account.Account`
    без предварительного получения данных аккаунта с помощью метода :meth:`FunPayAPI.account.Account.get`.
    """

    def __init__(self):
        pass

    def __str__(self):
        return "Необходимо получить данные об аккаунте с помощью метода Account.get()"


class RequestFailedError(Exception):
    """
    Исключение, которое возбуждается, если статус код ответа != 200.
    """

    def __init__(self, response: requests.Response):
        """
        :param response: объект ответа.
        """
        self.response = response
        self.status_code = response.status_code
        self.url = response.request.url
        self.request_headers = response.request.headers
        if "cookie" in self.request_headers:
            self.request_headers["cookie"] = "HIDDEN"
        self.request_body = response.request.body
        self.log_response = False

    def short_str(self):
        return f"Ошибка запроса к {self.url}. (Статус-код: {self.status_code})"

    def __str__(self):
        msg = f"Ошибка запроса к {self.url} .\n" \
              f"Метод: {self.response.request.method} .\n" \
              f"Статус-код ответа: {self.status_code} .\n" \
              f"Заголовки запроса: {self.request_headers} .\n" \
              f"Тело запроса: {self.request_body} .\n" \
              f"Текст ответа: {self.response.text}"
        if self.log_response:
            msg += f"\n{self.response.content.decode()}"
        return msg


class RateLimitedError(Exception):
    """
    Исключение, которое возбуждается, если запрос не был отправлен: после ответа 429 запросы к этому адресу
    приостановлены дольше, чем :meth:`FunPayAPI.account.Account.method` готов ждать
    (см. :attr:`FunPayAPI.account.Account.MAX_429_WAIT`).
    """
    def __init__(self, url: str, key: str, wait: float):
        self.url: str = url
        """Адрес запроса, который не был отправлен."""
        self.key: str = key
        """Адрес, для которого действует пауза (см. :meth:`FunPayAPI.account.Account._429_key`)."""
        self.wait: float = wait
        """Сколько секунд осталось до окончания паузы."""

    def short_str(self):
        return f"Запросы к {self.key} приостановлены после ответа 429 еще на {self.wait:.0f} сек. "                f"Запрос {self.url} не отправлен."

    def __str__(self):
        return self.short_str()


class UnauthorizedError(RequestFailedError):
    """
    Исключение, которое возбуждается, если не удалось найти идентифицирующий аккаунт элемент и / или произошло другое
    событие, указывающее на отсутствие авторизации.
    """

    def __init__(self, response):
        super(UnauthorizedError, self).__init__(response)

    def short_str(self):
        return "Не авторизирован (возможно, введен неверный golden_key?)."


class AccountBlockedError(UnauthorizedError):
    """
    Исключение, которое возбуждается, если аккаунт заблокирован
    (`banned: true` в ответе `/api/account/get` или перенаправление на `/account/blocked`).
    """

    def __init__(self, response, ban: dict | None = None):
        super(AccountBlockedError, self).__init__(response)
        self.ban: dict | None = ban
        """Данные блокировки из `/api/account/get` (`expires_at`, `reason`, `comment`) или None, если неизвестны."""

    def short_str(self):
        if not self.ban:
            return "Аккаунт заблокирован."
        expires_at = self.ban.get("expires_at") or "навсегда"
        return f"Аккаунт заблокирован (причина: {self.ban.get('reason')}, до: {expires_at})."


class WithdrawError(RequestFailedError):
    """
    Исключение, которое возбуждается, если произошла ошибка при попытке вывести средства с аккаунта.
    """

    def __init__(self, response, error_message: str | None):
        super(WithdrawError, self).__init__(response)
        self.error_message = error_message
        if not self.error_message:
            self.log_response = True

    def short_str(self):
        return f"Произошла ошибка при выводе средств с аккаунта{f': {self.error_message}' if self.error_message else '.'}"


class RaiseError(RequestFailedError):
    """
    Исключение, которое возбуждается, если произошла ошибка при попытке поднять лоты.
    """

    def __init__(self, response, category: types.Category, error_message: str | None, wait_time: int | None):
        super(RaiseError, self).__init__(response)
        self.category = category
        self.error_message = error_message
        self.wait_time = wait_time

    def short_str(self):
        return f"Не удалось поднять лоты категории \"{self.category.name}\"" \
               f"{f': {self.error_message}' if self.error_message else '.'}"


class ImageUploadError(RequestFailedError):
    """
    Исключение, которое возбуждается, если произошла ошибка при выгрузке изображения.
    """

    def __init__(self, response: requests.Response, error_message: str | None):
        super(ImageUploadError, self).__init__(response)
        self.error_message = error_message
        if not self.error_message:
            self.log_response = True

    def short_str(self):
        return f"Произошла ошибка при выгрузке изображения{f': {self.error_message}' if self.error_message else '.'}"


class MessageNotDeliveredError(RequestFailedError):
    """
    Исключение, которое возбуждается, если при отправке сообщения произошла ошибка.
    """

    def __init__(self, response: requests.Response, error_message: str | None, chat_id: int):
        super(MessageNotDeliveredError, self).__init__(response)
        self.error_message = error_message
        self.chat_id = chat_id
        if not self.error_message:
            self.log_response = True

    def short_str(self):
        return f"Не удалось отправить сообщение в чат {self.chat_id}" \
               f"{f': {self.error_message}' if self.error_message else '.'}"


class FeedbackEditingError(RequestFailedError):
    """
    Исключение, которое возбуждается, если при добавлении / редактировании / удалении отзыва / ответа на отзыв
    произошла ошибка.
    """

    def __init__(self, response: requests.Response, error_message: str | None, order_id: str):
        super(FeedbackEditingError, self).__init__(response)
        self.error_message = error_message
        self.order_id = order_id
        if not self.error_message:
            self.log_response = True

    def short_str(self):
        return f"Не удалось изменить состояние отзыва / ответа на отзыв на заказ {self.order_id}" \
               f"{f': {self.error_message}' if self.error_message else '.'}"


class LotParsingError(RequestFailedError):
    """
    Исключение, которое возбуждается, если при получении полей лота произошла ошибка.
    """

    def __init__(self, response: requests.Response, error_message: str | None, lot_id: int):
        super(LotParsingError, self).__init__(response)
        self.error_message = error_message
        self.lot_id = lot_id
        if not self.error_message:
            self.log_response = True

    def short_str(self):
        return f"Не удалось получить данные лота {self.lot_id}" \
               f"{f': {self.error_message}' if self.error_message else '.'}"


class LotSavingError(RequestFailedError):
    """
    Исключение, которое возбуждается, если при сохранении лота произошла ошибка.
    """

    def __init__(self, response: requests.Response, error_message: str | None, lot_id: int, errors: dict[str, str]):
        super(LotSavingError, self).__init__(response)
        self.error_message = error_message
        self.lot_id = lot_id
        self.errors = errors
        if not self.error_message:
            self.log_response = True

    def short_str(self):
        return f"Не удалось сохранить лот {self.lot_id}" \
               f"{f': {self.error_message}' if self.error_message else '.'}"


class RefundError(RequestFailedError):
    """
    Исключение, которое возбуждается, если при возврате средств за заказ произошла ошибка.
    """

    def __init__(self, response: requests.Response, error_message: str | None, order_id: str):
        super(RefundError, self).__init__(response)
        self.error_message = error_message
        self.order_id = order_id
        if not self.error_message:
            self.log_response = True

    def short_str(self):
        return f"Не удалось вернуть средства по заказу {self.order_id}" \
               f"{f': {self.error_message}' if self.error_message else '.'}"


def is_temporary_error(error: BaseException) -> bool:
    """
    Является ли ошибка временным сбоем, после которого запрос имеет смысл повторить:
    ошибка сети / тайм-аут, ответ 5xx (в т.ч. после исчерпания повторов HTTP-адаптера).

    Отказы самого FunPay (ошибка авторизации, ошибка сохранения лота, отказ в возврате, ответ 4xx и т.д.)
    временными не считаются: повтор получит тот же ответ. 429 тоже: его уже повторял
    :meth:`FunPayAPI.account.Account.method`, а повтор поверх этого только продлит ограничение.
    """
    if isinstance(error, RequestFailedError):
        return type(error) is RequestFailedError and error.status_code >= 500
    return isinstance(error, (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
                              requests.exceptions.RetryError, TimeoutError, ConnectionError))
