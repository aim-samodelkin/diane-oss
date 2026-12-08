"""Перевод объектов Telethon в типы Дайаны. Тексты сообщений никуда не пишем."""

from typing import Any

from telethon import utils
from telethon.tl import types

from diane.reader.types import ChatInfo, ChatKind, MessageInfo, PersonInfo


def chat_info(
    entity: types.User | types.Chat | types.Channel,
    self_id: int,
    participants: int | None = None,
) -> ChatInfo:
    chat_id: int = utils.get_peer_id(entity)
    if isinstance(entity, types.User):
        title = " ".join(p for p in (entity.first_name, entity.last_name) if p)
        return ChatInfo(
            id=chat_id,
            kind=ChatKind.PRIVATE,
            title=title,
            participants=participants,
            is_bot=bool(entity.bot),
            is_self=entity.id == self_id,
        )
    count = participants if participants is not None else entity.participants_count
    if isinstance(entity, types.Channel):
        kind = ChatKind.SUPERGROUP if entity.megagroup else ChatKind.CHANNEL
    else:
        kind = ChatKind.GROUP
    return ChatInfo(
        id=chat_id,
        kind=kind,
        title=entity.title or "",
        participants=count,
        is_bot=False,
        is_self=False,
    )


def person_info(user: types.User) -> PersonInfo:
    return PersonInfo(
        id=user.id,
        first_name=user.first_name,
        last_name=user.last_name,
        username=user.username,
        is_bot=bool(user.bot),
    )


def _media(media: Any) -> tuple[str | None, dict[str, Any]]:
    if media is None:
        return None, {}
    if isinstance(media, types.MessageMediaPhoto):
        return "photo", {}
    if isinstance(media, types.MessageMediaDocument):
        return _document(media.document)
    if isinstance(media, types.MessageMediaWebPage):
        return "webpage", {}
    if isinstance(
        media, types.MessageMediaGeo | types.MessageMediaGeoLive | types.MessageMediaVenue
    ):
        return "geo", {}
    if isinstance(media, types.MessageMediaContact):
        return "contact", {}
    if isinstance(media, types.MessageMediaPoll):
        return "poll", {}
    return "other", {}


def _document(doc: Any) -> tuple[str, dict[str, Any]]:
    if not isinstance(doc, types.Document):
        return "document", {}
    kind = "document"
    meta: dict[str, Any] = {}
    for attr in doc.attributes:
        if isinstance(attr, types.DocumentAttributeFilename):
            meta["file_name"] = attr.file_name
        elif isinstance(attr, types.DocumentAttributeAudio):
            kind = "voice" if attr.voice else "audio"
            meta["duration"] = attr.duration
        elif isinstance(attr, types.DocumentAttributeVideo):
            if kind == "document":
                kind = "video"
            meta["duration"] = attr.duration
        elif isinstance(attr, types.DocumentAttributeSticker):
            kind = "sticker"
    if doc.size is not None:
        meta["size"] = doc.size
    if doc.mime_type:
        meta["mime_type"] = doc.mime_type
    return kind, meta


def message_info(msg: types.Message, chat_id: int) -> MessageInfo:
    sender_id: int | None
    if msg.out:
        sender_id = None  # свой id подставит сервис
    elif msg.from_id is not None:
        sender_id = utils.get_peer_id(msg.from_id)
    elif isinstance(msg.peer_id, types.PeerUser):
        sender_id = chat_id
    else:
        sender_id = None
    media_type, media_meta = _media(msg.media)
    return MessageInfo(
        chat_id=chat_id,
        message_id=msg.id,
        sender_id=sender_id,
        date=msg.date,
        text=msg.message or "",
        reply_to=(
            msg.reply_to.reply_to_msg_id
            if isinstance(msg.reply_to, types.MessageReplyHeader)
            else None
        ),
        is_outgoing=bool(msg.out),
        media_type=media_type,
        media_meta=media_meta,
    )
