"""
В данном модуле описаны все типы пакета FunPayAPI
"""
from __future__ import annotations

import copy
import re
from typing import Literal, overload, Optional

import FunPayAPI.common.enums
from .common.utils import RegularExpressions
from .common.enums import MessageTypes, OrderStatuses, SubCategoryTypes, Currency
import datetime


class BaseOrderInfo:
    """
    Класс, представляющий информацию о заказе.
    """

    def __init__(self):
        self._order: Order | None = None
        """Объект заказа"""
        self._order_attempt_made: bool = False
        """Пытались ли уже получить заказ?"""
        self._order_attempt_error: bool = False
        """Возникла ли ошибка при получении заказа?"""


class ChatShortcut(BaseOrderInfo):
    """
    Данный класс представляет виджет чата со страницы https://funpay.com/chat/

    :param id_: ID чата.
    :type id_: :obj:`int`

    :param name: название чата (никнейм собеседника).
    :type name: :obj:`str`

    :param last_message_text: текст последнего сообщения в чате (макс. 250 символов).
    :type last_message_text: :obj:`str`

    :param unread: флаг "непрочитанности" (`True`, если чат не прочитан (оранжевый). `False`, если чат прочитан).
    :type unread: :obj:`bool`

    :param html: HTML код виджета чата.
    :type html: :obj:`str`

    :param determine_msg_type: определять ли тип последнего сообщения?
    :type determine_msg_type: :obj:`bool`, опционально

    :param node_name: буквенный ID чата (data-name, например users-123-456), если FunPay его отдал.
    :type node_name: :obj:`str` or :obj:`None`, опционально

    :param interlocutor_id: ID собеседника (из node_name, без ID текущего аккаунта) или None, если определить не удалось.
    :type interlocutor_id: :obj:`int` or :obj:`None`, опционально
    """

    def __init__(self, id_: int, name: str, last_message_text: str, node_msg_id: int, user_msg_id: int,
                 unread: bool, html: str, determine_msg_type: bool = True, node_name: str | None = None,
                 interlocutor_id: int | None = None):
        self.id: int = id_
        """ID чата."""
        self.node_name: str | None = node_name or None
        """Буквенный ID чата (data-name, например users-123-456)."""
        self.interlocutor_id: int | None = interlocutor_id
        """ID собеседника или None, если определить не удалось."""
        self.name: str | None = name if name else None
        """Название чата (никнейм собеседника)."""
        self.last_message_text: str = last_message_text
        """Текст последнего сообщения в чате (макс. 250 символов)."""
        self.last_by_bot: bool | None = None
        """Отправлено ли последнее сообщение ботом?"""
        self.last_by_vertex: bool | None = None
        """Отпралено ли последнее сообщение через Vertex?"""
        self.unread: bool = unread
        """Флаг \"непрочитанности\" (если True - в чате есть непрочитанные сообщения)."""
        self.node_msg_id: int = node_msg_id
        """ID последнего сообщения в чате."""
        self.user_msg_id: int = user_msg_id
        """ID последнего прочитанного сообщения."""
        self.last_message_type: MessageTypes | None = None if not determine_msg_type else self.get_last_message_type()
        """Тип последнего сообщения."""
        self.html: str = html
        """HTML код виджета чата."""
        BaseOrderInfo.__init__(self)

    def get_last_message_type(self) -> MessageTypes:
        """
        Определяет тип последнего сообщения в чате на основе регулярных выражений из MessageTypesRes.

        !Внимание! Результат определения типа сообщения данным методом не является правильным в 100% случаев, т.к. он
        основан на сравнении с регулярными выражениями.
        Возможны "ложные срабатывание", если пользователь напишет "поддельное" сообщение, которое совпадет с одним из
        регулярных выражений.

        :return: тип последнего сообщения.
        :rtype: :class:`FunPayAPI.common.enums.MessageTypes`
        """
        res = RegularExpressions()
        if res.DISCORD.search(self.last_message_text):
            return MessageTypes.DISCORD

        if res.DEAR_VENDORS.search(self.last_message_text):
            return MessageTypes.DEAR_VENDORS

        if res.ORDER_PURCHASED.findall(self.last_message_text) and res.ORDER_PURCHASED2.findall(self.last_message_text):
            return MessageTypes.ORDER_PURCHASED

        if res.ORDER_ID.search(self.last_message_text) is None:
            return MessageTypes.NON_SYSTEM

        # Регулярные выражения выставлены в порядке от самых часто-используемых к самым редко-используемым
        sys_msg_types = {
            MessageTypes.ORDER_CONFIRMED: res.ORDER_CONFIRMED,
            MessageTypes.NEW_FEEDBACK: res.NEW_FEEDBACK,
            MessageTypes.NEW_FEEDBACK_ANSWER: res.NEW_FEEDBACK_ANSWER,
            MessageTypes.FEEDBACK_CHANGED: res.FEEDBACK_CHANGED,
            MessageTypes.FEEDBACK_DELETED: res.FEEDBACK_DELETED,
            MessageTypes.REFUND: res.REFUND,
            MessageTypes.FEEDBACK_ANSWER_CHANGED: res.FEEDBACK_ANSWER_CHANGED,
            MessageTypes.FEEDBACK_ANSWER_DELETED: res.FEEDBACK_ANSWER_DELETED,
            MessageTypes.ORDER_CONFIRMED_BY_ADMIN: res.ORDER_CONFIRMED_BY_ADMIN,
            MessageTypes.PARTIAL_REFUND: res.PARTIAL_REFUND,
            MessageTypes.ORDER_REOPENED: res.ORDER_REOPENED,
            MessageTypes.REFUND_BY_ADMIN: res.REFUND_BY_ADMIN
        }

        for i in sys_msg_types:
            if sys_msg_types[i].search(self.last_message_text):
                return i
        else:
            return MessageTypes.NON_SYSTEM

    def __str__(self):
        return self.last_message_text


class FeedEvent:
    """
    Событие из ленты событий аккаунта (`GET /api/events/get`).

    :param cursor: курсор события.
    :type cursor: :obj:`str`

    :param type_: тип события (например, `order.paid`). Могут появляться новые типы.
    :type type_: :obj:`str`

    :param created_at: время события (UTC).
    :type created_at: :class:`datetime.datetime`

    :param order_id: ID заказа (для событий `order.*`).
    :type order_id: :obj:`str` or :obj:`None`

    :param role: роль аккаунта в заказе: `seller` или `buyer` (для событий `order.*`).
    :type role: :obj:`str` or :obj:`None`
    """
    def __init__(self, cursor: str, type_: str, created_at: datetime.datetime,
                 order_id: str | None = None, role: str | None = None):
        self.cursor: str = cursor
        self.type: str = type_
        self.created_at: datetime.datetime = created_at
        self.order_id: str | None = order_id
        self.role: str | None = role


class EventsPage:
    """
    Страница ленты событий аккаунта.

    :param events: события в порядке добавления в ленту.
    :type events: :obj:`list` of :class:`FunPayAPI.types.FeedEvent`

    :param next_cursor: курсор для следующего запроса.
    :type next_cursor: :obj:`str`

    :param has_more: есть ли в ленте еще события после next_cursor?
    :type has_more: :obj:`bool`

    :param cursor_expired: верно ли, что с переданного курсора ленту прочитать уже нельзя?
    :type cursor_expired: :obj:`bool`
    """
    def __init__(self, events: list[FeedEvent], next_cursor: str, has_more: bool, cursor_expired: bool):
        self.events: list[FeedEvent] = events
        self.next_cursor: str = next_cursor
        self.has_more: bool = has_more
        self.cursor_expired: bool = cursor_expired


class BuyerViewing:
    """
    Данный класс представляет поле "Покупатель смотрит"
    """

    def __init__(self, buyer_id: int, link: str | None, text: str | None, tag: str | None, html: str | None = None):
        """
        :param buyer_id: ID покупателя.
        :param link: Ссылка на лот, который он просматривает.
        :param text: Текстовое описание лота.
        :param tag: Тег события.
        :param html: Исходный HTML-код блока просмотра (если необходимо).
        """
        self.buyer_id: int = buyer_id
        self.link: str | None = link
        self.text: str | None = text
        self.tag: str | None = tag
        self.html: str | None = html
        self.is_viewing_lot: bool = bool(self.link)

    @property
    def lot_id(self) -> str | int | None:
        if self.is_viewing_lot:
            id_ = self.link.split("=")[-1]
            return int(id_) if id_.isdigit() else id_
        else:
            return None

    @property
    def subcategory_type(self) -> SubCategoryTypes | None:
        if self.is_viewing_lot:
            return SubCategoryTypes.COMMON if "/lots/" in self.link else SubCategoryTypes.CURRENCY
        else:
            return None




class Chat:
    """
    Данный класс представляет личный чат.

    :param id_: ID чата.
    :type id_: :obj:`int`

    :param name: название чата (никнейм собеседника).
    :type name: :obj:`str`

    :param looking_link: ссылка на лот, который смотрит собеседник.
    :type looking_link: :obj:`str` or :obj:`None`

    :param looking_text: название лота, который смотрит собеседник.
    :type looking_text: :obj:`str` or :obj:`None`

    :param html: HTML код чата.
    :type html: :obj:`str`

    :param messages: последние 100 сообщений чата.
    :type messages: :obj:`list` of :class:`FunPayAPI.types.Message` or :obj:`None`
    """

    def __init__(self, id_: int, name: str, looking_link: str | None, looking_text: str | None,
                 html: str, messages: Optional[list[Message]] = None):
        self.id: int = id_
        """ID чата."""
        self.name: str = name
        """Название чата (никнейм собеседника)."""
        self.looking_link: str | None = looking_link
        """Ссылка на лот, который в данный момент смотрит собеседник."""
        self.looking_text: str | None = looking_text
        """Название лота, который в данный момент смотрит собеседник."""
        self.html: str = html
        """HTML код чата."""
        self.messages: list[Message] = messages or []
        """Последние 100 сообщений чата."""


class Message(BaseOrderInfo):
    """
    Данный класс представляет отдельное сообщение.

    :param id_: ID сообщения.
    :type id_: :obj:`int`

    :param text: текст сообщения (если есть).
    :type text: :obj:`str` or :obj:`None`

    :param chat_id: ID чата, в котором находится данное сообщение.
    :type chat_id: :obj:`int` or :obj:`str`

    :param chat_name: название чата, в котором находится данное сообщение.
    :type chat_name: :obj:`str` or :obj:`None`

    :param author: никнейм автора сообщения.
    :type author: :obj:`str`, or :obj:`None`

    :param author_id: ID автора сообщения.
    :type author_id: :obj:`int`

    :param html: HTML код сообщения.
    :type html: :obj:`str`

    :param image_link: ссылка на изображение из сообщения (если есть).
    :type image_link: :obj:`str` or :obj:`None`, опционально

    :param determine_msg_type: определять ли тип сообщения.
    :type determine_msg_type: :obj:`bool`, опционально

    :param node_name: буквенный ID чата из ответа FunPay (node.name, например users-123-456 или flood-...).
    :type node_name: :obj:`str` or :obj:`None`, опционально
    """

    def __init__(self, id_: int, text: str | None, chat_id: int | str, chat_name: str | None,
                 interlocutor_id: int | None,
                 author: str | None, author_id: int, html: str,
                 image_link: str | None = None, image_name: str | None = None,
                 determine_msg_type: bool = True, badge_text: Optional[str] = None, tag: Optional[str] = None,
                 node_name: str | None = None):
        self.id: int = id_
        """ID сообщения."""
        self.text: str | None = text
        """Текст сообщения."""
        self.chat_id: int | str = chat_id
        """ID чата."""
        self.node_name: str | None = node_name or None
        """Буквенный ID чата из ответа FunPay (users-X-Y, flood-... и т.д.) или None, если его нет."""
        self.chat_name: str | None = chat_name
        """Название чата."""
        self.interlocutor_id: int | None = interlocutor_id
        """ID собеседника"""
        self.buyer_viewing: BuyerViewing | None = None
        """Лот, который смотрит собеседник (если включена настройка)"""
        self.type: MessageTypes | None = None if not determine_msg_type else self.get_message_type()
        """Тип сообщения."""
        self.author: str | None = author
        """Автор сообщения."""
        self.author_id: int = author_id
        """ID автора сообщения."""
        self.html: str = html
        """HTML-код сообщения."""
        self.image_link: str | None = image_link
        """Ссылка на изображение в сообщении (если оно есть)."""
        self.image_name: str | None = image_name
        """Название изображения (если оно есть)."""
        self.by_bot: bool = False
        """Отправлено ли сообщение с помощью :meth:`FunPayAPI.Account.send_message`?"""
        self.by_vertex: bool = False
        """Отправлено ли сообщение через FunPay Vertex?"""
        self.badge: str | None = badge_text
        """Текст бэйджика тех. поддержки или автовыдачи FunPay."""
        self.is_employee: bool = False
        """Является ли пользователь сотрудником?"""
        self.is_support: bool = False
        """Наличие бэйджика поддержки."""
        self.is_moderation: bool = False
        """Наличие бэйджика модерации."""
        self.is_arbitration: bool = False
        """Наличие бэйджика арбитража."""
        self.is_autoreply: bool = False
        """Наличие бэйджика автоответа."""
        self.initiator_username: str | None = None
        """Ник пользователя, который выполнил действие (для системных сообщений)."""
        self.initiator_id: int | None = None
        """ID пользователя, который выполнил действие (для системных сообщений)."""
        self.i_am_seller: bool | None = None
        """Являемся ли мы продавцом по заказу (для системных сообщений)."""
        self.i_am_buyer: bool | None = None
        """Являемся ли мы покупателем по заказу (для системных сообщений)."""
        self.tag: str | None = tag

        BaseOrderInfo.__init__(self)

    def get_message_type(self) -> MessageTypes:
        """
        Определяет тип сообщения на основе регулярных выражений из MessageTypesRes.

        Внимание! Данный способ определения типа сообщения не является 100% правильным, т.к. он основан на сравнении с
        регулярными выражениями. Возможно ложное "срабатывание", если пользователь напишет "поддельное" сообщение,
        которое совпадет с одним из регулярных выражений.
        Рекомендуется делать проверку на author_id == 0.

        :return: тип последнего сообщения в чате.
        :rtype: :class:`FunPayAPI.common.enums.MessageTypes`
        """
        if not self.text:
            return MessageTypes.NON_SYSTEM

        res = RegularExpressions()
        if res.DISCORD.search(self.text):
            return MessageTypes.DISCORD
        if res.DEAR_VENDORS.search(self.text):
            return MessageTypes.DEAR_VENDORS

        if res.ORDER_PURCHASED.findall(self.text) and res.ORDER_PURCHASED2.findall(self.text):
            return MessageTypes.ORDER_PURCHASED

        if res.ORDER_ID.search(self.text) is None:
            return MessageTypes.NON_SYSTEM

        # Регулярные выражения выставлены в порядке от самых часто-используемых к самым редко-используемым
        sys_msg_types = {
            MessageTypes.ORDER_CONFIRMED: res.ORDER_CONFIRMED,
            MessageTypes.NEW_FEEDBACK: res.NEW_FEEDBACK,
            MessageTypes.NEW_FEEDBACK_ANSWER: res.NEW_FEEDBACK_ANSWER,
            MessageTypes.FEEDBACK_CHANGED: res.FEEDBACK_CHANGED,
            MessageTypes.FEEDBACK_DELETED: res.FEEDBACK_DELETED,
            MessageTypes.REFUND: res.REFUND,
            MessageTypes.FEEDBACK_ANSWER_CHANGED: res.FEEDBACK_ANSWER_CHANGED,
            MessageTypes.FEEDBACK_ANSWER_DELETED: res.FEEDBACK_ANSWER_DELETED,
            MessageTypes.ORDER_CONFIRMED_BY_ADMIN: res.ORDER_CONFIRMED_BY_ADMIN,
            MessageTypes.PARTIAL_REFUND: res.PARTIAL_REFUND,
            MessageTypes.ORDER_REOPENED: res.ORDER_REOPENED,
            MessageTypes.REFUND_BY_ADMIN: res.REFUND_BY_ADMIN
        }

        for i in sys_msg_types:
            if sys_msg_types[i].search(self.text):
                return i
        else:
            return MessageTypes.NON_SYSTEM

    def __str__(self):
        return self.text if self.text is not None else self.image_link if self.image_link is not None else ""


class OrderShortcut(BaseOrderInfo):
    """
    Данный класс представляет виджет заказа со страницы https://funpay.com/orders/trade

    :param id_: ID заказа.
    :type id_: :obj:`str`

    :param description: описание заказа.
    :type description: :obj:`str`

    :param price: цена заказа.
    :type price: :obj:`float`

    :param currency: валюта заказа.
    :type currency: :class:`FunPayAPI.common.enums.Currency`

    :param buyer_username: никнейм покупателя.
    :type buyer_username: :obj:`str`

    :param buyer_id: ID покупателя.
    :type buyer_id: :obj:`int`

    :param chat_id: ID чата (или его текстовое обозначение).
    :type chat_id: :obj:`int` or :obj:`str`

    :param status: статус заказа.
    :type status: :class:`FunPayAPI.common.enums.OrderStatuses`

    :param date: дата создания заказа.
    :type date: :class:`datetime.datetime`

    :param subcategory_name: название подкатегории, к которой относится заказ.
    :type subcategory_name: :obj:`str`

    :param subcategory: подкатегория, к которой относится заказ.
    :type subcategory: :class:`FunPayAPI.types.SubCategory` or :obj:`None`

    :param html: HTML код виджета заказа.
    :type html: :obj:`str`

    :param dont_search_amount: не искать кол-во товара.
    :type dont_search_amount: :obj:`bool`, опционально
    """

    def __init__(self, id_: str, description: str, price: float, currency: Currency,
                 buyer_username: str, buyer_id: int, chat_id: int | str, status: OrderStatuses,
                 date: datetime.datetime, subcategory_name: str, subcategory: SubCategory | None,
                 html: str, dont_search_amount: bool = False):
        self.id: str = id_ if not id_.startswith("#") else id_[1:]
        """ID заказа."""
        self.description: str = description
        """Описание заказа."""
        self.price: float = price
        """Цена заказа."""
        self.currency: Currency = currency
        """Валюта заказа."""
        self.amount: int | None = self.parse_amount() if not dont_search_amount else None
        """Кол-во товаров."""
        self.buyer_username: str = buyer_username
        """Никнейм покупателя."""
        self.buyer_id: int = buyer_id
        """ID покупателя."""
        self.chat_id: int | str = chat_id
        """ID чата."""
        self.status: OrderStatuses = status
        """Статус заказа."""
        self.date: datetime.datetime = date
        """Дата создания заказа."""
        self.subcategory_name: str = subcategory_name
        """Название подкатегории, к которой относится заказ."""
        self.subcategory: SubCategory | None = subcategory
        """Подкатегория, к которой относится заказ."""
        self.html: str = html
        """HTML код виджета заказа."""
        BaseOrderInfo.__init__(self)

    @property
    def node_name(self) -> str | int:
        """Буквенный ID чата заказа (users-X-Y). То же, что :attr:`chat_id` - для единообразия с сообщениями и чатами."""
        return self.chat_id

    def parse_amount(self) -> int:
        """
        Парсит кол-во купленного товара (ищет подстроку по регулярному выражению).

        :return: кол-во купленного товара.
        :rtype: :obj:`int`
        """
        res = RegularExpressions()
        result = res.PRODUCTS_AMOUNT.findall(self.description)
        if result:
            return int(result[0][0].replace(" ", ""))
        return 1

    def __str__(self):
        return self.description

class Server:
    def __init__(self, id_: int, name: str | None = None):
        self.id: int = id_
        self.name = name

class Side:
    def __init__(self, id_: int, name: str | None = None):
        self.id: int = id_
        self.name = name

class Order(BaseOrderInfo):
    """
    Данный класс представляет заказ со страницы https://funpay.com/orders/<ORDER_ID>/

    :param id_: ID заказа.
    :type id_: :obj:`str`

    :param status: статус заказа.
    :type status: :class:`FunPayAPI.common.enums.OrderStatuses`

    :param subcategory: подкатегория, к которой относится заказ.
    :type subcategory: :class:`FunPayAPI.types.SubCategory` or :obj:`None`

    :param server: сервер.
    :type server: :obj:`FunPayAPI.types.Server` or :obj:`None`

    :param side: сторона.
    :type side: :obj:`FunPayAPI.types.Side` or :obj:`None`

    :param fields: поля оплаченного лота.
    :type fields: :obj:`dict` of :class:`FunPayAPI.types.LotField`

    :param amount: количество товара (может быть дробным).
    :type amount: :obj:`int` or :obj:`float`

    :param sum_: сумма заказа.
    :type sum_: :obj:`float`

    :param currency: валюта заказа.
    :type currency: :class:`FunPayAPI.common.enums.Currency`

    :param player: имя персонажа.
    :type player: :obj:`str` or :obj:`None`

    :param buyer_id: ID покупателя.
    :type buyer_id: :obj:`int`

    :param buyer_username: никнейм покупателя.
    :type buyer_username: :obj:`str` or :obj:`None`

    :param seller_id: ID продавца.
    :type seller_id: :obj:`int`

    :param seller_username: никнейм продавца.
    :type seller_username: :obj:`str` or :obj:`None`

    :param chat_id: ID чата (или его текстовое обозначение).
    :type chat_id: :obj:`int` or :obj:`str`

    :param review: объект отзыва на заказ.
    :type review: :class:`FunPayAPI.types.Review` or :obj:`None`

    :param order_secrets: список товаров автовыдачи FunPay.
    :type order_secrets: :obj:`list` of :obj:`str`

    :param locale: локаль заказа.
    :type locale: :obj:`Literal["ru", "en", "uk"]`

    :param date: дата создания заказа.
    :type date: :class:`datetime.datetime` or :obj:`None`, опционально

    :param subcategory_name: название подкатегории, к которой относится заказ.
    :type subcategory_name: :obj:`str`, опционально

    :param api_description: строка описания заказа от FunPay (как в списке продаж/покупок, на языке запроса).
    :type api_description: :obj:`str`, опционально

    :param offer_id: ID заказанного лота (лот после заказа мог быть изменен или удален).
    :type offer_id: :obj:`int` or :obj:`None`, опционально
    """
    def __init__(self, id_: str, status: OrderStatuses, subcategory: SubCategory | None,
                 server: Server | None, side: Side | None,
                 fields: dict[str, LotField], amount: int, sum_: float, currency: Currency, player: str | None,
                 buyer_id: int, buyer_username: str | None,
                 seller_id: int, seller_username: str | None,
                 chat_id: str | int,
                 review: Review | None, order_secrets: list[str], locale: Literal["ru", "en", "uk"],
                 date: datetime.datetime | None = None, subcategory_name: str = "",
                 api_description: str = "", offer_id: int | None = None):
        self.id: str = id_ if not id_.startswith("#") else id_[1:]
        """ID заказа."""
        self.status: OrderStatuses = status
        """Статус заказа."""
        self.subcategory: SubCategory | None = subcategory
        """Подкатегория, к которой относится заказ."""
        self.fields: dict[str, LotField] = fields
        """Поля оплаченного лота."""
        self.sum: float = sum_
        """Сумма заказа."""
        self.currency: Currency = currency
        """Валюта заказа."""
        self.buyer_id: int = buyer_id
        """ID покупателя."""
        self.buyer_username: str | None = buyer_username
        """Никнейм покупателя."""
        self.seller_id: int = seller_id
        """ID продавца."""
        self.seller_username: str | None = seller_username
        """Никнейм продавца."""
        self.chat_id: str | int = chat_id
        """ID чата."""
        self.review: Review | None = review
        """Объект отзыва заказа."""
        self.amount: int | float = amount
        """Количество."""
        self.locale: Literal["ru", "en"] = "en" if locale == "en" else "ru"
        """Язык заказа (для выбора значений по умолчанию для краткого/подробного описания)."""
        self.player: str | None = player
        """Имя персонажа."""
        self.server: Server | None = server
        """Выбранный сервер."""
        self.side: Side | None = side
        """Выбранная сторона."""
        self.order_secrets: list[str] = order_secrets
        """Список товаров автовыдачи FunPay заказа."""
        self.date: datetime.datetime | None = date
        """Дата создания заказа (как в списке продаж)."""
        self.subcategory_name: str = subcategory_name
        """Название подкатегории, к которой относится заказ."""
        self.api_description: str = api_description
        """Строка описания заказа от FunPay (может быть пустой, формулировки меняются на стороне сайта)."""
        self.offer_id: int | None = offer_id
        """ID заказанного лота (None - заказ не лота или поле не получено). Лот мог быть изменен или удален."""
        self.html: str = ""
        """HTML код виджета заказа (всегда пустой: заказ получен через API)."""
        self.is_event_order: bool = False
        """Заказ из события Runner'а (см. :meth:`for_event`)."""
        BaseOrderInfo.__init__(self)
        # заказ уже полный: Cardinal.get_order_from_object не должен запрашивать его повторно
        self._order = self
        self._order_attempt_made = True

    @property
    def price(self) -> float:
        """Цена заказа. То же, что :attr:`sum` - как у :class:`OrderShortcut`."""
        return self.sum

    @property
    def description(self) -> str:
        """
        Описание заказа как в списке продаж: строка от FunPay (:attr:`api_description`), а если ее нет - собирается
        из полей заказа (единицы измерения числовых полей, например "4кк фейма", в нее не попадают).
        """
        if self.api_description:
            return self.api_description
        parts = [i.name for i in (self.server, self.side) if i]
        parts.append(self.short_description)
        parts.extend(self.get_field_value_any(key) for key in self.fields
                     if key not in ("payment_msg", "desc", "summary"))
        if self.amount and self.amount > 1:
            parts.append(f"{self.amount} {'pcs.' if self.locale == 'en' else 'шт.'}")
        parts.append(self.player)
        return ", ".join(str(i) for i in parts if i)

    def for_event(self) -> Order:
        """
        Копия заказа для событий :class:`FunPayAPI.updater.events.NewOrderEvent` и
        :class:`FunPayAPI.updater.events.OrderStatusChangedEvent`: там, где раньше был :class:`OrderShortcut`.
        Отличается тем, что ее строковое представление и переменные описания в текстах - как у него,
        а :meth:`cardinal.Cardinal.get_order_from_object` возвращает исходный заказ.
        """
        order = copy.copy(self)
        order.is_event_order = True
        order.amount = self.amount or 1  # может быть дробным
        order.buyer_username = self.buyer_username or ""
        order.date = self.date or datetime.datetime.now()
        order._order = self
        return order

    @property
    def node_name(self) -> str | int:
        """Буквенный ID чата заказа (users-X-Y). То же, что :attr:`chat_id` - для единообразия с сообщениями и чатами."""
        return self.chat_id

    def get_field(self, key: str) -> LotField | None:
        """
        Возвращает объект поля лота по его ключу.

        :param key: ключ поля.
        :type key: :obj:`str`

        :return: объект поля лота.
        :rtype: :class:`FunPayAPI.types.LotField` or :obj:`None`
        """
        return self.fields.get(key)

    def get_field_value(self, key: str, locale: Literal["ru", "en"] = "ru") -> str | None:
        """
        Возвращает значение поля лота по его ключу и локали.

        :param key: ключ поля.
        :type key: :obj:`str`

        :param locale: локаль значения.
        :type locale: :obj:`Literal["ru", "en"]`

        :return: значение поля.
        :rtype: :obj:`str` or :obj:`None`
        """
        field = self.get_field(key)
        if not field:
            return None
        if isinstance(field.value, dict):
            return field.value.get(locale)
        return field.value

    def get_field_value_any(self, key: str) -> str | None:
        """
        Возвращает значение поля лота по его ключу,
        используя приоритет локали заказа.

        :param key: ключ поля.
        :type key: :obj:`str`

        :return: значение поля.
        :rtype: :obj:`str` or :obj:`None`
        """
        locales = [self.locale] + [l for l in ("ru", "en") if l != self.locale]
        for locale in locales:
            value = self.get_field_value(key, locale)
            if value:
                return value
        return None

    @property
    def short_description(self) -> str | None:
        return self.get_field_value_any("summary")

    @property
    def title(self) -> str:
        return self.short_description

    @property
    def full_description(self) -> str:
        return self.get_field_value_any("desc")

    @property
    def payment_msg(self) -> str:
        return self.get_field_value_any("payment_msg")

    @property
    def lot_params(self) -> list[tuple[str, str]]:
        result = []
        for key, field in self.fields.items():
            if key in ("payment_msg", "desc", "summary"):
                continue
            v = self.get_field_value_any(key)
            result.append((field.name, v))
        return result

    @property
    def lot_params_text(self) -> str | None:
        """
        Возвращает параметры лота из заказа в виде строки.
        """
        result = None
        for key, field in self.fields.items():
            if key in ("payment_msg", "desc", "summary"):
                continue
            v = self.get_field_value_any(key)
            if not v:
                continue
            s = f"{v} {field.name}" if (isinstance(v, int) or str(v).isdigit()) else v
            result = f'{result}, {s}' if result else s
        return result

    @property
    def lot_params_dict(self) -> dict[str, str]:
        """
        Возвращает параметры лота из заказа в виде словаря.

        !!! Если названия дублируются - часть данных будет утеряна. !!!
        """
        d = {}
        for key, field in self.fields.items():
            if key in ("payment_msg", "desc", "summary"):
                continue
            d[field.name] = self.get_field_value_any(key)
        return d

    @property
    def character_name(self) -> str | None:
        """Имя персонажа"""
        return self.player

    def __str__(self):
        return self.description if self.is_event_order else f"#{self.id}"


class Category:
    """
    Класс, описывающий категорию (игру).

    :param id_: ID категории (game_id / data-id).
    :type id_: :obj:`int`

    :param name: название категории (игры).
    :type name: :obj:`str`

    :param subcategories: подкатегории.
    :type subcategories: :obj:`list` of :class:`FunPayAPI.types.SubCategory` or :obj:`None`, опционально
    """

    def __init__(self, id_: int, name: str, subcategories: list[SubCategory] | None = None, position: int = 100_000):
        self.id: int = id_
        """ID категории (game_id / data-id)."""
        self.name: str = name
        """Название категории (игры)."""
        self.__subcategories: list[SubCategory] = subcategories or []
        """Список подкатегорий."""
        self.position = position
        """Порядковый номер игры в списке игр (по алфавиту)"""
        self.__sorted_subcategories: dict[SubCategoryTypes, dict[int, SubCategory]] = {
            SubCategoryTypes.COMMON: {},
            SubCategoryTypes.CURRENCY: {}
        }
        for i in self.__subcategories:
            self.__sorted_subcategories[i.type][i.id] = i

    def add_subcategory(self, subcategory: SubCategory):
        """
        Добавляет подкатегорию в список подкатегорий.

        :param subcategory: объект подкатегории.
        :type subcategory: :class:`FunPayAPI.types.SubCategory`
        """
        if subcategory not in self.__subcategories:
            self.__subcategories.append(subcategory)
            self.__sorted_subcategories[subcategory.type][subcategory.id] = subcategory

    def get_subcategory(self, subcategory_type: SubCategoryTypes, subcategory_id: int) -> SubCategory | None:
        """
        Возвращает объект подкатегории.

        :param subcategory_type: тип подкатегории.
        :type subcategory_type: :class:`FunPayAPI.common.enums.SubCategoryTypes`

        :param subcategory_id: ID подкатегории.
        :type subcategory_id: :obj:`int`

        :return: объект подкатегории или None, если подкатегория не найдена.
        :rtype: :class:`FunPayAPI.types.SubCategory` or :obj:`None`
        """
        return self.__sorted_subcategories[subcategory_type].get(subcategory_id)

    def get_subcategories(self) -> list[SubCategory]:
        """
        Возвращает все подкатегории данной категории (игры).

        :return: все подкатегории данной категории (игры).
        :rtype: :obj:`list` of :class:`FunPayAPI.types.SubCategory`
        """
        return self.__subcategories

    def get_sorted_subcategories(self) -> dict[SubCategoryTypes, dict[int, SubCategory]]:
        """
        Возвращает все подкатегории данной категории (игры) в виде словаря {type: {ID: подкатегория}}.

        :return: все подкатегории данной категории (игры) в виде словаря {type: ID: подкатегория}}.
        :rtype: :obj:`dict` {:class:`FunPayAPI.common.enums.SubCategoryTypes`: :obj:`dict` {:obj:`int`, :class:`FunPayAPI.types.SubCategory`}}
        """
        return self.__sorted_subcategories


class SubCategory:
    """
    Класс, описывающий подкатегорию.

    :param id_: ID подкатегории.
    :type id_: :obj:`int`

    :param name: название подкатегории.
    :type name: :obj:`str`

    :param type_: тип лотов подкатегории.
    :type type_: :class:`FunPayAPI.common.enums.SubCategoryTypes`

    :param category: родительская категория (игра).
    :type category: :class:`FunPayAPI.types.Category`
    """

    def __init__(self, id_: int, name: str, type_: SubCategoryTypes, category: Category, position: int = 100_000):
        self.id: int = id_
        """ID подкатегории."""
        self.name: str = name
        """Название подкатегории."""
        self.type: SubCategoryTypes = type_
        """Тип подкатегории."""
        self.category: Category = category
        """Родительская категория (игра)."""
        self.position: int = position
        """Порядковый номер подкатегории в общем списке игр (для сортировки)"""
        self.fullname: str = f"{self.name} {self.category.name}"
        """Полное название подкатегории."""
        self.public_link: str = f"https://funpay.com/chips/{id_}/" if type_ is SubCategoryTypes.CURRENCY else \
            f"https://funpay.com/lots/{id_}/"
        """Публичная ссылка на список лотов подкатегории."""
        self.private_link: str = f"{self.public_link}trade"
        """Приватная ссылка на список лотов подкатегории (для редактирования лотов)."""

    @property
    def is_common(self):
        return self.type == SubCategoryTypes.COMMON

    @property
    def is_lots(self):
        return self.is_common

    @property
    def is_currency(self):
        return self.type == SubCategoryTypes.CURRENCY

    @property
    def is_chips(self):
        return self.is_currency

    @property
    def ui_name(self):
        return f"{self.category.name} / {self.name}"

    def telegram_text(self, link: Literal["private", "public", None] = None) -> str:
        if link == "private":
            return f"<a href='{self.private_link}'>{self.ui_name}</a>"
        if link == "public":
            return f"<a href='{self.public_link}'>{self.ui_name}</a>"
        return self.ui_name

class LotField:
    def __init__(self, id: str, value: str | dict, name: str = None, field_type_id: str | None = None):
        self.id: str = id
        self.value: str | dict = value
        self.name: str = name
        self.field_type_id: str = field_type_id

class LotFields:
    """
    Класс, описывающий поля лота со страницы редактирования лота.

    :param lot_id: ID лота.
    :type lot_id: :obj:`int`

    :param fields: словарь с полями.
    :type fields: :obj:`dict`

    :param subcategory: подкатегория, к которой относится лот.
    :type subcategory: :class:`FunPayAPI.types.SubCategory` or :obj:`None`

    :param currency: валюта лота.
    :type currency: :class:`FunPayAPI.common.enums.Currency`

    :param calc_result: объект рассчитанной комиссии лота.
    :type calc_result: :class:`FunPayAPI.types.CalcResult` or :obj:`None`

    :param db_amount: количество в БД FunPay, нужно для определения фактической активности лота.
    :type db_amount: :class:`int` or :obj:`None`
    """

    def __init__(self, lot_id: int, fields: dict, subcategory: SubCategory | None = None,
                 currency: Currency = Currency.UNKNOWN, calc_result: CalcResult | None = None,
                 db_amount: int | None = None):
        self.lot_id: int = lot_id
        """ID лота."""
        self.__fields: dict = fields
        """Поля лота."""

        self.title_ru: str = self.__fields.get("fields[summary][ru]", "")
        """Русское краткое описание (название) лота."""
        self.title_en: str = self.__fields.get("fields[summary][en]", "")
        """Английское краткое описание (название) лота."""
        self.description_ru: str = self.__fields.get("fields[desc][ru]", "")
        """Русское полное описание лота."""
        self.description_en: str = self.__fields.get("fields[desc][en]", "")
        """Английское полное описание лота."""
        self.payment_msg_ru: str = self.__fields.get("fields[payment_msg][ru]", "")
        """Русское сообщение покупателю после оплаты"""
        self.payment_msg_en: str = self.__fields.get("fields[payment_msg][en]", "")
        """Английское сообщение покупателю после оплаты"""
        self.images: list[int] = [int(i) for i in self.__fields.get("fields[images]", "").split(",") if i]
        """ID изображений лота"""
        self.auto_delivery: bool | None = bool(self.__fields["auto_delivery"]) if "auto_delivery" in self.__fields else None
        """Включена ли автовыдача FunPay"""
        self.secrets: list[str] = [i for i in self.__fields.get("secrets", "").strip().split("\n") if i]
        """Товары встроенной автовыдачи FunPay"""
        self._amount: int | None = self.__fields.get("amount")
        if self._amount is not None:
            self._amount = int(self._amount) if bool(self._amount) else 0
        """Кол-во товара (значение поля "Наличие")."""
        self.price: float = float(i) if (i := self.__fields.get("price")) else None
        """Цена за 1шт."""
        self.active: bool = False if db_amount == 0 else self.__fields.get("active") == "on"
        """Активен ли лот."""
        self.deactivate_after_sale: bool | None = bool(self.__fields["deactivate_after_sale"]) if "deactivate_after_sale" in self.__fields else None
        """Деактивировать ли лот после продажи."""
        self.subcategory: SubCategory | None = subcategory
        """Подкатегория лота"""
        self.currency: Currency = currency
        """Валюта лота."""
        self.csrf_token: str | None = self.__fields.get("csrf_token")
        """CSRF-токен"""
        self.calc_result: CalcResult | None = calc_result

    @property
    def amount(self) -> int | None:
        """Кол-во товара:

        Кол-во товаров в автовыдаче FunPay, если она включена в лоте.
        None, если у товара нет поля "Наличие"
        Наличие
        """
        if self.auto_delivery:
            return len(self.secrets)
        return self._amount

    @amount.setter
    def amount(self, value: int | None):
        self._amount = value

    @property
    def public_link(self) -> str:
        """Публичная ссылка на лот."""
        return f"https://funpay.com/lots/offer?id={self.lot_id}"

    @property
    def private_link(self) -> str:
        """Приватная ссылка на лот (на изменение лота)."""
        return f"https://funpay.com/lots/offerEdit?offer={self.lot_id}"

    @property
    def fields(self) -> dict[str, str]:
        """
        Возвращает все поля лота в виде словаря.

        :return: все поля лота в виде словаря.
        :rtype: :obj:`dict` {:obj:`str`: :obj:`str`}
        """
        return self.__fields

    def edit_fields(self, fields: dict[str, str]):
        """
        Редактирует переданные поля лота.

        :param fields: поля лота, которые нужно заменить, и их значения.
        :type fields: obj:`dict` {:obj:`str`: :obj:`str`}
        """
        self.__fields.update(fields)

    def set_fields(self, fields: dict):
        """
        Сбрасывает текущие поля лота и устанавливает переданные.
        !НЕ РЕДАКТИРУЕТ СВОЙСТВА ЭКЗЕМЛПЯРА!

        :param fields: поля лота.
        :type fields: :obj:`dict` {:obj:`str`: :obj:`str`}
        """
        self.__fields = fields

    def renew_fields(self) -> LotFields:
        """
        Обновляет :py:obj:`~__fields` (возвращается в методе :meth:`FunPayAPI.types.LotFields.get_fields`),
        основываясь на свойствах экземпляра.
        Необходимо вызвать перед сохранением лота на FunPay после изменения любого свойства экземпляра.

        :return: экземпляр класса :class:`FunPayAPI.types.LotFields` с новыми полями лота.
        :rtype: :class:`FunPayAPI.types.LotFields`
        """
        self.__fields["offer_id"] = str(self.lot_id or 0)
        self.__fields["fields[summary][ru]"] = self.title_ru
        self.__fields["fields[summary][en]"] = self.title_en
        self.__fields["fields[desc][ru]"] = self.description_ru
        self.__fields["fields[desc][en]"] = self.description_en
        self.__fields["fields[payment_msg][ru]"] = self.payment_msg_ru
        self.__fields["fields[payment_msg][en]"] = self.payment_msg_en
        self.__fields["price"] = str(self.price) if self.price is not None else ""
        self.__fields["active"] = "on" if self.active else ""
        self.__fields["fields[images]"] = ",".join(map(str, self.images))
        self.__fields["secrets"] = "\n".join(self.secrets)
        self.__fields["csrf_token"] = self.csrf_token

        if self._amount is not None:
            self.__fields["amount"] = self._amount or ""
        else:
            self.__fields.pop("amount", None)

        if self.deactivate_after_sale is not None:
            self.__fields["deactivate_after_sale"] = "on" if self.deactivate_after_sale else ""
        else:
            self.__fields.pop("deactivate_after_sale", None)

        if self.auto_delivery is not None:
            self.__fields["auto_delivery"] = "on" if self.auto_delivery else ""
        else:
            self.__fields.pop("auto_delivery", None)

        return self


class ChipOffer:
    def __init__(self, lot_id: str, active: bool = False, server: str | None = None,
                 side: str | None = None, price: float | None = None, amount: int | None = None):
        self.lot_id = lot_id
        self.active = active
        self.server = server
        self.side = side
        self.price = price
        self.amount = amount

    @property
    def key(self):
        s = "".join([f"[{i}]" for i in self.lot_id.split("-")[3:]])
        return f"offers{s}"


class ChipFields:
    def __init__(self, account_id: int, subcategory_id: int, fields: dict[str, str]):
        self.subcategory_id = subcategory_id
        self.__fields = fields

        self.min_sum = float(i) if (i := self.__fields.get("options[chip_min_sum]")) else None
        self.account_id: int = account_id
        """ID аккаунта FunPay"""
        self.game_id = int(self.__fields.get("game"))
        """ID игры"""
        self.csrf_token: str | None = self.__fields.get("csrf_token")
        """CSRF-токен"""

        self.chip_offers: dict[str, ChipOffer] = {}
        self.__parse_offers()

    @property
    def fields(self) -> dict[str, str]:
        """
        Возвращает все поля лота в виде словаря.

        :return: все поля лота в виде словаря.
        :rtype: :obj:`dict` {:obj:`str`: :obj:`str`}
        """
        return self.__fields

    def renew_fields(self) -> ChipFields:
        """
        Обновляет :py:obj:`~__fields` (возвращается в методе :meth:`FunPayAPI.types.ChipFields.get_fields`),
        основываясь на свойствах экземпляра.
        Необходимо вызвать перед сохранением лота на FunPay после изменения любого свойства экземпляра.

        :return: экземпляр класса :class:`FunPayAPI.types.ChipFields` с новыми полями лота.
        :rtype: :class:`FunPayAPI.types.ChipFields`
        """
        self.__fields["game"] = str(self.game_id)
        self.__fields["chip"] = str(self.subcategory_id)
        self.__fields["options[chip_min_sum]"] = str(self.min_sum) if self.min_sum is not None else ""
        self.__fields["csrf_token"] = self.csrf_token
        for chip_offer in self.chip_offers.values():
            key = chip_offer.key
            self.__fields[f"{key}[amount]"] = str(chip_offer.amount) if chip_offer.amount is not None else ""
            self.__fields[f"{key}[price]"] = str(chip_offer.price) if chip_offer.price is not None else ""
            if chip_offer.active:
                self.__fields[f"{key}[active]"] = "on"
            else:
                self.__fields.pop(f"{key}[active]", None)
        return self

    def __parse_offers(self):
        for k, v in self.__fields.items():
            if not k.startswith("offers"):
                continue
            nums = re.findall(r'\d+', k)
            key = "-".join(list(map(str, nums)))
            offer_id = f"{self.account_id}-{self.game_id}-{self.subcategory_id}-{key}"
            if offer_id not in self.chip_offers:
                self.chip_offers[offer_id] = ChipOffer(offer_id)
            chip_offer = self.chip_offers[offer_id]
            field = k.split("[")[-1].rstrip("]")
            if field == "active":
                chip_offer.active = v == "on"
            elif field == "price":
                chip_offer.price = float(v) if v else None
            elif field == "amount":
                chip_offer.amount = int(v) if v else None


class LotPage:
    """
    Класс, описывающий поля лота со страницы лота (https://funpay.com/lots/offer?id=XXXXXXXXXX).

    :param lot_id: ID лота.
    :type lot_id: :obj:`int`

    :param subcategory: Подкатегория, к которой относится лот.
    :type subcategory: :obj:`types.SubCategory` or :obj:`None`

    :param short_description: Краткое описание лота.
    :type short_description: :obj:`str` or None

    :param full_description: Подробное описание лота.
    :type full_description: :obj:`str` or None

    :param image_urls: Список URL-адресов изображений лота.
    :type image_urls: :obj:`list` of `str`

    :param seller_id: ID продавца.
    :type seller_id: :obj:`int`

    :param seller_username: Юзернейм продавца.
    :type seller_username: :obj:`str`

    :param subcategory_id: ID подкатегории.
    :type subcategory_id: :obj:`int` or :obj:`None`

    :param price: Цена лота «от» (минимальная среди способов оплаты формы покупки, как в таблице раздела).
    :type price: :obj:`float` or :obj:`None`

    :param currency: Валюта цены.
    :type currency: :obj:`Currency`
    """

    def __init__(self, lot_id: int, subcategory: SubCategory | None, short_description: str | None,
                 full_description: str | None, image_urls: list[str], seller_id: int, seller_username: str,
                 subcategory_id: int | None = None, price: float | None = None, currency: Currency = Currency.UNKNOWN) -> None:
        self.lot_id: int = lot_id
        """ID лота"""
        self.subcategory: SubCategory | None = subcategory
        """Подкатегория"""
        self.short_description: str | None = short_description
        """Краткое описание"""
        self.full_description: str | None = full_description
        """Подробное описание"""
        self.image_urls = image_urls
        """Список URL-адресов изображений лота."""
        self.seller_id: int = seller_id
        """"ID продавца"""
        self.seller_username: str = seller_username
        """Юзернейм продавца"""
        self.subcategory_id: int | None = (subcategory_id if subcategory_id is not None
                                           else (subcategory.id if subcategory else None))
        """ID подкатегории (доступен и тогда, когда сам объект подкатегории неизвестен - например, у анонимного аккаунта)"""
        self.price: float | None = price
        """Цена лота для покупателя (как в таблице раздела, «от X»): минимальная цена среди способов оплаты формы покупки.
        None, если форму покупки на странице распарсить не удалось."""
        self.currency: Currency = currency
        """Валюта, в которой указана :attr:`price` (зависит от куки cy / валюты аккаунта)."""

    @property
    def seller_url(self) -> str:
        """Cсылка на продавца"""
        return f"https://funpay.com/users/{self.seller_id}/"


class SellerShortcut:
    """
    Класс, описывающий объект пользователя из таблицы предложений.
    """

    def __init__(self, id_: int, username: str, online: bool, stars: None | int, reviews: int,
                 html: str):
        self.id: int = id_
        """ID пользователя."""
        self.username: str = username
        """Никнейм пользователя."""
        self.online: bool = online
        """Онлайн ли пользователь."""
        self.stars: int | None = stars
        """Количество звезд."""
        self.reviews: int = reviews
        """Количество отзывов."""
        self.html: str = html
        """HTML код страницы пользователя."""

    @property
    def link(self):
        return f"https://funpay.com/users/{self.id}/"


class LotShortcut:
    """
    Данный класс представляет виджет лота.

    :param id_: ID лота.
    :type id_: :obj:`int` or :obj:`str`

    :param server: название сервера (если указан в лоте).
    :type server: :obj:`str` or :obj:`None`

    :param side: название стороны (если указана в лоте).
    :type side: :obj:`str` or :obj:`None`

    :param description: краткое описание (название) лота.
    :type description: :obj:`str` or :obj:`None`

    :param price: цена лота.
    :type price: :obj:`float`

    :param currency: валюта лота.
    :type currency: :class:`FunPayAPI.common.enums.Currency`

    :param subcategory: подкатегория лота.
    :type subcategory: :class:`FunPayAPI.types.SubCategory`

    :param html: HTML код виджета лота.
    :type html: :obj:`str`
    """

    def __init__(self, id_: int | str, server: str | None, side: str | None,
                 description: str | None, amount: int | None, price: float, currency: Currency,
                 subcategory: SubCategory | None,
                 seller: SellerShortcut | None, auto: bool, promo: bool | None, attributes: dict[str, int | str] | None,
                 html: str):
        self.id: int | str = id_
        if isinstance(self.id, str) and self.id.isnumeric():
            self.id = int(self.id)
        """ID лота."""
        self.server: str | None = server
        """Название сервера (если указан)."""
        self.side: str | None = side
        """Сторона (если указана)."""
        self.description: str | None = description
        """Краткое описание (название) лота."""
        self.title: str | None = description
        """Краткое описание (название) лота."""
        self.amount: int | None = amount
        """Количество"""
        self.price: float = price
        """Цена лота."""
        self.currency: Currency = currency
        """Валюта лота."""
        self.seller: SellerShortcut | None = seller
        """Объект продавца (только для лотов из талицы)."""
        self.auto: bool = auto
        """Включена ли автовыдача FunPay у лота?"""
        self.promo: bool | None = promo
        """В закрепе ли лот? (только для лотов из таблицы)"""
        self.attributes: dict[str, int | str] | None = attributes
        """Атрибуты лота (только для лотов из таблицы)"""
        self.subcategory: SubCategory = subcategory
        """Подкатегория лота."""
        self.html: str = html
        """HTML-код виджета лота."""
        self.public_link: str = f"https://funpay.com/chips/offer?id={self.id}" \
            if self.subcategory.type is SubCategoryTypes.CURRENCY else f"https://funpay.com/lots/offer?id={self.id}"
        """Публичная ссылка на лот."""


class MyLotShortcut:
    """
    Данный класс представляет виджет лота со страницы https://funpay.com/lots/000/trade.

    :param id_: ID лота.
    :type id_: :obj:`int` or :obj:`str`

    :param server: название сервера (если указан в лоте).
    :type server: :obj:`str` or :obj:`None`

    :param side: название стороны (если указана в лоте).
    :type side: :obj:`str` or :obj:`None`

    :param description: краткое описание (название) лота.
    :type description: :obj:`str` or :obj:`None`

    :param price: цена лота.
    :type price: :obj:`float`

    :param currency: валюта лота.
    :type currency: :class:`FunPayAPI.common.enums.Currency`

    :param subcategory: подкатегория лота.
    :type subcategory: :class:`FunPayAPI.types.SubCategory`

    :param html: HTML код виджета лота.
    :type html: :obj:`str`
    """

    def __init__(self, id_: int | str, server: str | None, side: str | None,
                 description: str | None, amount: int | None, price: float, currency: Currency,
                 subcategory: SubCategory | None, auto: bool, active: bool,
                 html: str):
        self.id: int | str = id_
        if isinstance(self.id, str) and self.id.isnumeric():
            self.id = int(self.id)
        """ID лота."""
        self.server: str | None = server
        """Название сервера (если указан)."""
        self.side: str | None = side
        """Сторона (если указана)."""
        self.description: str | None = description
        """Краткое описание (название) лота."""
        self.title: str | None = description
        """Краткое описание (название) лота."""
        self.amount: int | None = amount
        """Количество"""
        self.price: float = price
        """Цена лота."""
        self.currency: Currency = currency
        """Валюта лота."""
        self.auto: bool = auto
        """Включена ли автовыдача FunPay у лота?"""
        self.subcategory: SubCategory = subcategory
        """Подкатегория лота."""
        self.active: bool = active
        """Активен ли лот?"""
        self.html: str = html
        """HTML-код виджета лота."""
        self.public_link: str = f"https://funpay.com/chips/offer?id={self.id}" \
            if self.subcategory.type is SubCategoryTypes.CURRENCY else f"https://funpay.com/lots/offer?id={self.id}"
        """Публичная ссылка на лот."""


class UserProfile:
    """
    Данный класс представляет пользователя FunPay.

    :param id_: ID пользователя.
    :type id_: :obj:`int`

    :param username: никнейм пользователя.
    :type username: :obj:`str`

    :param profile_photo: ссылка на фото профиля.
    :type profile_photo: :obj:`str`

    :param online: онлайн ли пользователь?
    :type online: :obj:`bool`

    :param banned: заблокирован ли пользователь?
    :type banned: :obj:`bool`

    :param html: HTML код страницы пользователя.
    :type html: :obj:`str`
    """

    def __init__(self, id_: int, username: str, profile_photo: str, online: bool, banned: bool, html: str):
        self.id: int = id_
        """ID пользователя."""
        self.username: str = username
        """Никнейм пользователя."""
        self.profile_photo: str = profile_photo
        """Ссылка на фото профиля."""
        self.online: bool = online
        """Онлайн ли пользователь."""
        self.banned: bool = banned
        """Заблокирован ли пользователь."""
        self.html: str = html
        """HTML код страницы пользователя."""
        self.__lots_ids: dict[int | str, LotShortcut] = {}
        """Все лоты пользователя в виде словаря {ID: лот}}"""
        self.__sorted_by_subcategory_lots: dict[SubCategory, dict[int | str, LotShortcut]] = {}
        """Все лоты пользователя в виде словаря {подкатегория: {ID: лот}}"""
        self.__sorted_by_subcategory_type_lots: dict[SubCategoryTypes, dict[int | str, LotShortcut]] = {
            SubCategoryTypes.COMMON: {},
            SubCategoryTypes.CURRENCY: {}
        }

    def get_lot(self, lot_id: int | str) -> LotShortcut | None:
        """
        Возвращает объект лота со страницы пользователя.

        :param lot_id: ID лота.
        :type lot_id: :obj:`int` or :obj:`str`

        :return: объект лота со страницы пользователя или `None`, если объект не найден.
        :rtype: :class:`FunPayAPI.types.LotShortcut` or :obj:`None`
        """
        if isinstance(lot_id, str) and lot_id.isnumeric():
            return self.__lots_ids.get(int(lot_id))
        return self.__lots_ids.get(lot_id)

    def get_lots(self) -> list[LotShortcut]:
        """
        Возвращает список всех лотов пользователя.

        :return: список всех лотов пользователя.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.LotShortcut`
        """
        return list(self.__lots_ids.values())

    @overload
    def get_sorted_lots(self, mode: Literal[1]) -> dict[int | str, LotShortcut]:
        ...

    @overload
    def get_sorted_lots(self, mode: Literal[2]) -> dict[SubCategory, dict[int | str, LotShortcut]]:
        ...

    @overload
    def get_sorted_lots(self, mode: Literal[3]) -> dict[SubCategoryTypes, dict[int | str, LotShortcut]]:
        ...

    def get_sorted_lots(self, mode: Literal[1, 2, 3]) -> dict[int | str, LotShortcut] | \
                                                         dict[SubCategory, dict[int | str, LotShortcut]] | \
                                                         dict[SubCategoryTypes, dict[int | str, LotShortcut]]:
        """
        Возвращает список всех лотов пользователя в виде словаря.

        :param mode: вариант словаря.\n
            1 - {ID: лот}\n
            2 - {подкатегория: {ID: лот}}\n
            3 - {тип лота: {ID: лот}}

        :return: список всех лотов пользователя в виде словаря.
        :rtype: :obj:`dict` {:obj:`int` or :obj:`str`: :class:`FunPayAPI.types.LotShortcut`} (`mode==1`) \n
            :obj:`dict` {:class:`FunPayAPI.types.SubCategory`: :obj:`dict` {:obj:`int` or :obj:`str`: :class:`FunPayAPI.types.LotShortcut`}} (`mode==2`) \n
            :obj:`dict` {:class:`FunPayAPI.common.enums.SubCategoryTypes`: :obj:`dict` {:obj:`int` or :obj:`str`: :class:`FunPayAPI.types.LotShortcut`}} (`mode==3`)
        """
        if mode == 1:
            return self.__lots_ids
        elif mode == 2:
            return self.__sorted_by_subcategory_lots
        else:
            return self.__sorted_by_subcategory_type_lots

    def update_lot(self, lot: LotShortcut):
        """
        Обновляет лот в списке лотов.

        :param lot: объект лота.
        """
        self.__lots_ids[lot.id] = lot
        if lot.subcategory not in self.__sorted_by_subcategory_lots:
            self.__sorted_by_subcategory_lots[lot.subcategory] = {}
        self.__sorted_by_subcategory_lots[lot.subcategory][lot.id] = lot
        self.__sorted_by_subcategory_type_lots[lot.subcategory.type][lot.id] = lot

    def add_lot(self, lot: LotShortcut):
        """
        Добавляет лот в список лотов.

        :param lot: объект лота.
        """
        if lot.id in self.__lots_ids:
            return
        self.update_lot(lot)

    def get_common_lots(self) -> list[LotShortcut]:
        """
        Возвращает список стандартных лотов со страницы пользователя.

        :return: Список стандартных лотов со страницы пользователя.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.LotShortcut`
        """
        return list(self.__sorted_by_subcategory_type_lots[SubCategoryTypes.COMMON].values())

    def get_currency_lots(self) -> list[LotShortcut]:
        """
        Возвращает список лотов-валют со страницы пользователя.

        :return: список лотов-валют со страницы пользователя.
        :rtype: :obj:`list` of :class:`FunPayAPI.types.LotShortcut`
        """
        return list(self.__sorted_by_subcategory_type_lots[SubCategoryTypes.CURRENCY].values())

    def __str__(self):
        return self.username


class Review:
    """
    Данный класс представляет отзыв на заказ.

    :param stars: кол-во звезд в отзыве.
    :type stars: :obj:`int` or :obj:`None`

    :param text: текст отзыва.
    :type text: :obj:`str` or :obj:`None`

    :param reply: текст ответа на отзыв.
    :type reply: :obj:`str` or :obj:`None`

    :param anonymous: анонимный ли отзыв?
    :type anonymous: :obj:`bool`

    :param html: HTML код отзыва.
    :type html: :obj:`str`

    :param hidden: скрыт ли отзыв?
    :type hidden: :obj:`bool`

    :param order_id: ID заказа, к которому относится отзыв.
    :type order_id: :obj:`str` or :obj:`None`, опционально

    :param author: автор отзыва.
    :type author: :obj:`str` or :obj:`None`, опционально

    :param author_id: ID автора отзыва.
    :type author_id: :obj:`int` or :obj:`None`, опционально

    :param by_bot: оставлен ли отзыв ботом?
    :type by_bot: :obj:`bool`

    :param reply_by_bot: оставлен ли ответ на отзыв ботом?
    :type reply_by_bot: :obj:`bool`
    """

    def __init__(self, stars: int | None, text: str | None, reply: str | None, anonymous: bool, html: str, hidden: bool,
                 order_id: str | None = None, author: str | None = None, author_id: int | None = None,
                 by_bot: bool = False, reply_by_bot: bool = False):
        self.stars: int | None = stars
        """Кол-во звезде в отзыве."""
        self.text: str | None = text
        """Текст отзыва."""
        self.reply: str | None = reply
        """Текст ответа на отзыв."""
        self.anonymous: bool = anonymous
        """Анонимный ли отзыв?"""
        self.html: str = html
        """HTML код отзыва."""
        self.hidden: bool = hidden
        """Скрыт ли отзыв?"""
        self.order_id: str | None = order_id[1:] if order_id and order_id.startswith("#") else order_id
        """ID заказа, к которому относится отзыв."""
        self.author: str | None = author
        """Автор отзыва."""
        self.author_id: int | None = author_id
        """ID автора отзыва."""
        self.by_bot: bool = by_bot
        """Оставлен ли отзыв ботом?"""
        self.reply_by_bot: bool = reply_by_bot
        """Оставлен ли ответ на отзыв ботом?"""


class Balance:
    """
    Данный класс представляет информацию о балансе аккаунта.

    Значения, о которых нет информации, равны None:
    - :meth:`FunPayAPI.account.Account.get_balance` (страница лота): общий и доступный к выводу баланс,
      deals - None;
    - :meth:`FunPayAPI.account.Account.get_api_balance` / :attr:`FunPayAPI.account.Account.balance`
      (`/api/account/get`): общий баланс и баланс сделок, available_* - None.

    :param total_rub: общий рублёвый баланс.
    :type total_rub: :obj:`float` or :obj:`None`

    :param available_rub: доступный к выводу рублёвый баланс.
    :type available_rub: :obj:`float` or :obj:`None`

    :param total_usd: общий долларовый баланс.
    :type total_usd: :obj:`float` or :obj:`None`

    :param available_usd: доступный к выводу долларовый баланс.
    :type available_usd: :obj:`float` or :obj:`None`

    :param total_eur: общий евро баланс.
    :type total_eur: :obj:`float` or :obj:`None`

    :param available_eur: доступный к выводу евро баланс.
    :type available_eur: :obj:`float` or :obj:`None`

    :param deals: баланс сделок (только в рублях).
    :type deals: :obj:`float` or :obj:`None`
    """

    def __init__(self, total_rub: float | None, available_rub: float | None, total_usd: float | None,
                 available_usd: float | None, total_eur: float | None, available_eur: float | None,
                 deals: float | None = None):
        self.total_rub: float | None = total_rub
        """Общий рублёвый баланс."""
        self.available_rub: float | None = available_rub
        """Доступный к выводу рублёвый баланс (None - нет информации)."""
        self.total_usd: float | None = total_usd
        """Общий долларовый баланс."""
        self.available_usd: float | None = available_usd
        """Доступный к выводу долларовый баланс (None - нет информации)."""
        self.total_eur: float | None = total_eur
        """Общий евро баланс."""
        self.available_eur: float | None = available_eur
        """Доступный к выводу евро баланс (None - нет информации)."""
        self.deals: float | None = deals
        """Баланс сделок в рублях (None - нет информации)."""


class PaymentMethod:
    """Объект, который описывает платежное средства при рассчете цены для покупателя"""

    def __init__(self, name: str | None, price: float, currency: Currency, position: int | None):
        self.name: str | None = name
        """Название"""
        self.price: float = price
        """Цена (с комиссией)"""
        self.currency: Currency = currency
        """Валюта"""
        self.position: int | None = position
        """Позиция для сортировки"""


class CalcResult:
    """Класс, описывающий ответ на запрос о рассчете комиссии раздела."""

    def __init__(self, subcategory_type: SubCategoryTypes, subcategory_id: int, methods: list[PaymentMethod],
                 price: float, min_price_with_commission: float | None, min_price_currency: Currency,
                 account_currency: Currency):
        self.subcategory_type: SubCategoryTypes = subcategory_type
        """Тип подкатегории."""
        self.subcategory_id: int = subcategory_id
        """ID подкатегории."""
        self.methods: list[PaymentMethod] = methods
        """Список платежных средств."""
        self.price: float = price
        """Цена без комиссии"""
        self.min_price_with_commission: float | None = min_price_with_commission
        """Минимальная цена с комиссией из ответа FunPay, наличие не обязательно."""
        self.min_price_currency: Currency = min_price_currency
        """Валюта минимальной цены"""
        self.account_currency = account_currency
        """Валюта аккаунта"""

    def get_coefficient(self, currency: Currency):
        """Отношение цены с комиссией в переданной валюте к цене без комиссии в валюте аккаунта."""
        if self.min_price_with_commission and currency == self.min_price_currency == self.account_currency:
            return self.min_price_with_commission / self.price
        else:
            res = min(filter(lambda x: x.currency == currency, self.methods), key=lambda x: x.price, default=None)
            if not res:
                raise Exception("Невозможно определить коэффициент комиссии.")
            return res.price / self.price

    @property
    def commission_coefficient(self) -> float:
        """Отношение цены с комиссией к цене без комиссии в валюте аккаунта."""
        return self.get_coefficient(self.account_currency)

    @property
    def commission_percent(self) -> float:
        """Процент комиссии."""
        return (self.commission_coefficient - 1) * 100

class Wallet:
    """Класс, описывающий кошелёк со страницы https://funpay.com/account/wallets"""

    def __init__(self, type_id: str, data: str, data_n: int | None = None,
                 detail_id: int | None = None, is_masked: bool = False, type_text: str | None = None):
        self.detail_id: int | None = detail_id
        self.type_id: str = type_id
        self.data: str = data
        self.is_masked: bool = is_masked
        self.type_text: str = type_text
        self.data_n: int | None = data_n


