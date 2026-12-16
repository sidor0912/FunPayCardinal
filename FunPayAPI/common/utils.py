"""
В данном модуле написаны вспомогательные функции.
"""

import string
import random
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from .enums import Currency

MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
    "січня": 1,
    "лютого": 2,
    "березня": 3,
    "квітня": 4,
    "травня": 5,
    "червня": 6,
    "липня": 7,
    "серпня": 8,
    "вересня": 9,
    "жовтня": 10,
    "листопада": 11,
    "грудня": 12,
    "January": 1,
    "February": 2,
    "March": 3,
    "April": 4,
    "May": 5,
    "June": 6,
    "July": 7,
    "August": 8,
    "September": 9,
    "October": 10,
    "November": 11,
    "December": 12
}

CURRENCY_MAP = {
    "RUB": Currency.RUB,
    "EUR": Currency.EUR,
    "USD": Currency.USD,
    "₽": Currency.RUB,
    "€": Currency.EUR,
    "$": Currency.USD,
    "¤": Currency.RUB,
}


def interlocutor_id_from_node_name(node_name: str | None, account_id: int | None) -> int | None:
    """
    Достает ID собеседника из буквенного ID личного чата (users-X-Y), исключая ID текущего аккаунта.

    :param node_name: буквенный ID чата (например, users-123-456).
    :param account_id: ID текущего аккаунта.

    :return: ID собеседника или None, если формат не тот или ID аккаунта в имени нет.
    """
    try:
        match = re.fullmatch(r"users-(\d+)-(\d+)", node_name or "")
        if not match or account_id is None:
            return None
        ids = [int(match.group(1)), int(match.group(2))]
        ids.remove(int(account_id))
        return ids[0]
    except (ValueError, TypeError):
        return None


def node_name_from_ids(user_id_1: int | str, user_id_2: int | str) -> str:
    """
    Буквенный ID личного чата двух пользователей (users-X-Y, ID по возрастанию).
    Обратная операция - :func:`interlocutor_id_from_node_name`.
    """
    return "users-{}-{}".format(*sorted((int(user_id_1), int(user_id_2))))


def random_tag() -> str:
    """
    Генерирует случайный тег для запроса (для runner'а).

    :return: сгенерированный тег.
    """
    return "".join(random.choice(string.digits + string.ascii_lowercase) for _ in range(10))


def backoff_delay(attempt: int, start: float, maximum: float) -> float:
    """
    Растущая пауза для повторной попытки: start * 2^attempt, не более maximum, со случайным разбросом ±20%
    (чтобы разные клиенты и потоки не повторяли запросы одновременно).

    :param attempt: номер повторной попытки, начиная с 0.
    :param start: пауза перед первой повторной попыткой (в секундах).
    :param maximum: максимальная пауза (в секундах), без учета разброса.

    :return: пауза в секундах.
    """
    return min(start * 2 ** min(attempt, 32), maximum) * random.uniform(0.8, 1.2)


def retry_delay_after_adapter(attempt: int) -> float:
    """
    Пауза перед повторной попыткой запроса, который HTTP-адаптер уже повторял (паузы 5 и 10 сек.):
    продолжает его ряд - примерно 20, 40, 80... сек. (не более 5 мин.).

    :param attempt: номер повторной попытки, начиная с 0.
    :return: пауза в секундах.
    """
    return backoff_delay(attempt + 2, 5, 300)


def parse_wait_time(response: str) -> int:
    """
    Парсит ответ FunPay на запрос о поднятии лотов.

    :param response: текст ответа.

    :return: Примерное время ожидание до следующего поднятия лотов (в секундах).
    """
    x = "".join([i for i in response if i.isdigit()])
    if "секунд" in response or "second" in response:
        return int(x) if x else 2
    elif "минут" in response or "хвилин" in response or "minute" in response:
        return (int(x) - 1 if x else 1) * 60
    elif "час" in response or "годин" in response or "hour" in response:
        return int((int(x) - 0.5 if x else 1) * 3600)
    else:
        return 10


def parse_currency(s: str) -> Currency:
    return CURRENCY_MAP.get(s, Currency.UNKNOWN)


def strip_invisible_suffix(text: str) -> str:
    end = len(text)
    while end > 0 and (text[end - 1].isspace() or unicodedata.category(text[end - 1]) == "Cf"):
        end -= 1
    return text[:end]

def parse_funpay_datetime(date_text: str) -> datetime:
    """Парсит время"""
    now = datetime.now(tz=timezone(timedelta(hours=3)))
    if any(today in date_text for today in ("сегодня", "сьогодні", "today")):  # сегодня, ЧЧ:ММ
        h, m = date_text.split(", ")[1].split(":")
        return datetime(now.year, now.month, now.day, int(h), int(m))
    elif any(yesterday in date_text for yesterday in ("вчера", "вчора", "yesterday")):  # вчера, ЧЧ:ММ
        h, m = date_text.split(", ")[1].split(":")
        temp = now - timedelta(days=1)
        return datetime(temp.year, temp.month, temp.day, int(h), int(m))
    elif date_text.count(" ") == 2:  # ДД месяца, ЧЧ:ММ
        split = date_text.split(", ")
        day, month = split[0].split()
        day, month = int(day), MONTHS[month]
        h, m = split[1].split(":")
        return datetime(now.year, month, day, int(h), int(m))
    else:  # ДД месяца ГГГГ, ЧЧ:ММ
        split = date_text.split(", ")
        day, month, year = split[0].split()
        day, month, year = int(day), MONTHS[month], int(year)
        h, m = split[1].split(":")
        return datetime(year, month, day, int(h), int(m))


class RegularExpressions(object):
    """
    В данном классе хранятся скомпилированные регулярные выражения, описывающие системные сообщения FunPay и прочие
    элементы текстов.
    Класс является singleton'ом.
    """

    def __new__(cls, *args, **kwargs):
        if not hasattr(cls, "instance"):
            setattr(cls, "instance", super(RegularExpressions, cls).__new__(cls))
        return getattr(cls, "instance")

    def __init__(self):
        self.ORDER_PURCHASED = \
            re.compile(r"(Покупатель|The buyer) [a-zA-Z0-9]+ (оплатил заказ|has paid for order) #[A-Z0-9]{8}\.")
        """
        Скомпилированное регулярное выражение, описывающее сообщение об оплате заказа.
        Лучше всего использовать вместе с MessageTypesRes.ORDER_PURCHASED2
        """

        self.ORDER_PURCHASED2 = re.compile(
            r"[a-zA-Z0-9]+, (не забудьте потом нажать кнопку («Подтвердить выполнение заказа»|«Подтвердить получение валюты»)\.|do not forget to press the («Confirm order fulfilment»|«Confirm currency receipt») button once you finish\.)")
        """
        Скомпилированное регулярное выражение, описывающее сообщение об оплате заказа (2).
        Лучше всего использовать вместе с MessageTypesRes.ORDER_PURCHASED
        """

        self.ORDER_CONFIRMED = re.compile(
            r"(Покупатель|The buyer) [a-zA-Z0-9]+ (подтвердил успешное выполнение заказа|has confirmed that order) #[A-Z0-9]{8} (и отправил деньги продавцу|has been fulfilled successfully and that the seller) [a-zA-Z0-9]+( has been paid)?\.")
        """
        Скомпилированное регулярное выражение, описывающее сообщение о подтверждении выполнения заказа.
        """

        self.NEW_FEEDBACK = re.compile(
            r"(Покупатель|The buyer) [a-zA-Z0-9]+ (написал отзыв к заказу|has given feedback to the order) #[A-Z0-9]{8}\."
        )
        """
        Скомпилированное регулярное выражение, описывающее сообщение о новом отзыве.
        """

        self.FEEDBACK_CHANGED = re.compile(
            r"(Покупатель|The buyer) [a-zA-Z0-9]+ (изменил отзыв к заказу|has edited their feedback to the order) #[A-Z0-9]{8}\."
        )

        """
        Скомпилированное регулярное выражение, описывающее сообщение об изменении отзыва.
        """

        self.FEEDBACK_DELETED = re.compile(
            r"(Покупатель|The buyer) [a-zA-Z0-9]+ (удалил отзыв к заказу|has deleted their feedback to the order) #[A-Z0-9]{8}\.")
        """
        Скомпилированное регулярное выражение, описывающее сообщение об удалении отзыва.
        """

        self.NEW_FEEDBACK_ANSWER = re.compile(
            r"(Продавец|The seller) [a-zA-Z0-9]+ (ответил на отзыв к заказу|has replied to their feedback to the order) #[A-Z0-9]{8}\."
        )

        """
        Скомпилированное регулярное выражение, описывающее сообщение о новом ответе на отзыв.
        """

        self.FEEDBACK_ANSWER_CHANGED = re.compile(
            r"(Продавец|The seller) [a-zA-Z0-9]+ (изменил ответ на отзыв к заказу|has edited a reply to their feedback to the order) #[A-Z0-9]{8}\."
        )
        """
        Скомпилированное регулярное выражение, описывающее сообщение об изменении ответа на отзыв.
        """

        self.FEEDBACK_ANSWER_DELETED = re.compile(
            r"(Продавец|The seller) [a-zA-Z0-9]+ (удалил ответ на отзыв к заказу|has deleted a reply to their feedback to the order) #[A-Z0-9]{8}\."
        )
        """
        Скомпилированное регулярное выражение, описывающее сообщение об удалении ответа на отзыв.
        """

        self.ORDER_REOPENED = re.compile(
            r"(Заказ|Order) #[A-Z0-9]{8} (открыт повторно|has been reopened)\."
        )

        """
        Скомпилированное регулярное выражение, описывающее сообщение о повтором открытии заказа.
        """

        self.REFUND = re.compile(
            r"(Продавец|The seller) [a-zA-Z0-9]+ (вернул деньги покупателю|has refunded the buyer) [a-zA-Z0-9]+ (по заказу|on order) #[A-Z0-9]{8}\."
        )

        """
        Скомпилированное регулярное выражение, описывающее сообщение о возврате денежных средств.
        """

        self.REFUND_BY_ADMIN = re.compile(
            r"(Администратор|The administrator) [a-zA-Z0-9]+ (вернул деньги покупателю|has refunded the buyer) [a-zA-Z0-9]+ (по заказу|on order) #[A-Z0-9]{8}\."
        )
        """
        Скомпилированное регулярное выражение, описывающее сообщение о возврате денежных средств администратором.
        """

        self.PARTIAL_REFUND = re.compile(
            r"(Часть средств по заказу|A part of the funds pertaining to the order) #[A-Z0-9]{8} (возвращена покупателю|has been refunded)\."
        )

        """
        Скомпилированное регулярное выражение, описывающее сообщение частичном о возврате денежных средств.
        """

        self.ORDER_CONFIRMED_BY_ADMIN = re.compile(
            r"(Администратор|The administrator) [a-zA-Z0-9]+ (подтвердил успешное выполнение заказа|has confirmed that order) #[A-Z0-9]{8} (и отправил деньги продавцу|has been fulfilled successfully and that the seller) [a-zA-Z0-9]+( has been paid)?\.")
        """
        Скомпилированное регулярное выражение, описывающее сообщение о подтверждении выполнения заказа администратором.
        """

        self.ORDER_ID = re.compile(r"#[A-Z0-9]{8}")
        """
        Скомпилированное регулярное выражение, описывающее ID заказа.
        """

        self.DISCORD = re.compile(
            r"(You can switch to|Вы можете перейти в) Discord\. (However, note that friending someone is considered a violation rules|Внимание: общение за пределами сервера FunPay считается нарушением правил)\.")
        """
        Скомпилированное регулярное выражение о предложении перехода в Discord.
        """
        self.DEAR_VENDORS = re.compile(
            r"(Уважаемые продавцы|Dear vendors), (не доверяйте сообщениям в чате|do not rely on chat messages)! (Перед выполнением заказа всегда проверяйте наличие оплаты в разделе «Мои продажи»|Before you process an order, you should always check whether you've been paid in «My sales» section)\.")
        """
        Скомпилированное регулярное выражение первого сообщения FunPay.
        """

        self.PRODUCTS_AMOUNT = re.compile(r",\s(\d{1,3}(?:\s?\d{3})*)\s(шт|pcs)\.")
        """
        Скомпилированное регулярное выражение, описывающее запись кол-ва товаров в заказе со страницы заказОВ.
        """

        self.PRODUCTS_AMOUNT_ORDER = re.compile(r"(\d{1,3}(?:\s?\d{3})*)\s(шт|pcs)\.")
        """
        Скомпилированное регулярное выражение, описывающее запись кол-ва товаров со страницы заказА.
        """

        self.EXCHANGE_RATE = re.compile(
            r"(You will receive payment in|Вы начнёте получать оплату в|Ви почнете одержувати оплату в)\s*(USD|RUB|EUR)\.\s*(Your offers prices will be calculated based on the exchange rate:|Цены ваших предложений будут пересчитаны по курсу|Ціни ваших пропозицій будуть перераховані за курсом)\s*([\d.,]+)\s*(₽|€|\$)\s*(за|for)\s*([\d.,]+)\s*(₽|€|\$)\.")
        """
        Скомпилированное регулярное выражение, описывающее фразу о смене валюты.
        """
