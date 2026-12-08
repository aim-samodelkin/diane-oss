from datetime import UTC, datetime

from telethon.tl import types

from diane.reader.mapping import chat_info, message_info, person_info
from diane.reader.types import ChatKind

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


def user(
    id: int = 7,
    first_name: str | None = "Аня",
    last_name: str | None = None,
    username: str | None = None,
    bot: bool = False,
) -> types.User:
    return types.User(id=id, first_name=first_name, last_name=last_name, username=username, bot=bot)


def channel(megagroup: bool = False, participants_count: int | None = None) -> types.Channel:
    return types.Channel(
        id=555,
        title="Канал",
        photo=types.ChatPhotoEmpty(),
        date=NOW,
        megagroup=megagroup,
        broadcast=not megagroup,
        participants_count=participants_count,
    )


def basic_chat(participants_count: int = 12) -> types.Chat:
    return types.Chat(
        id=321,
        title="Группа",
        photo=types.ChatPhotoEmpty(),
        participants_count=participants_count,
        date=NOW,
        version=1,
    )


def msg(
    message: str = "привет",
    media: types.TypeMessageMedia | None = None,
    reply_to: int | None = None,
    out: bool = False,
    from_id: types.TypePeer | None = None,
) -> types.Message:
    return types.Message(
        id=42,
        peer_id=types.PeerUser(user_id=10),
        date=NOW,
        message=message,
        out=out,
        from_id=from_id,
        media=media,
        reply_to=types.MessageReplyHeader(reply_to_msg_id=reply_to) if reply_to else None,
    )


def photo_media() -> types.MessageMediaPhoto:
    return types.MessageMediaPhoto(photo=types.PhotoEmpty(id=1))


def doc_media(
    attributes: list[types.TypeDocumentAttribute],
    mime_type: str = "application/octet-stream",
    size: int = 1000,
) -> types.MessageMediaDocument:
    doc = types.Document(
        id=1,
        access_hash=1,
        file_reference=b"",
        date=NOW,
        mime_type=mime_type,
        size=size,
        dc_id=2,
        attributes=attributes,
    )
    return types.MessageMediaDocument(document=doc)


def voice_msg(duration: int) -> types.Message:
    attrs: list[types.TypeDocumentAttribute] = [
        types.DocumentAttributeAudio(duration=duration, voice=True)
    ]
    return msg(message="", media=doc_media(attrs, mime_type="audio/ogg", size=2048))


def test_megagroup_is_supergroup() -> None:
    assert chat_info(channel(megagroup=True), self_id=1).kind is ChatKind.SUPERGROUP


def test_broadcast_is_channel() -> None:
    assert chat_info(channel(megagroup=False), self_id=1).kind is ChatKind.CHANNEL


def test_basic_chat_is_group() -> None:
    info = chat_info(basic_chat(12), self_id=1)
    assert info.kind is ChatKind.GROUP
    assert info.participants == 12
    assert info.id == -321


def test_channel_marked_id_and_participants_argument() -> None:
    info = chat_info(channel(megagroup=True, participants_count=5), self_id=1, participants=30)
    assert info.id == -1000000000555
    assert info.participants == 30


def test_user_title_is_full_name() -> None:
    info = chat_info(user(first_name="Аня", last_name="К"), 1)
    assert info.title == "Аня К"
    assert info.kind is ChatKind.PRIVATE
    assert info.id == 7


def test_user_bot_flag() -> None:
    assert chat_info(user(bot=True), 1).is_bot


def test_self_dialog_marked() -> None:
    assert chat_info(user(id=1), self_id=1).is_self
    assert not chat_info(user(id=2), self_id=1).is_self


def test_person_info() -> None:
    p = person_info(user(first_name="Аня", last_name="К", username="anya"))
    assert (p.id, p.first_name, p.last_name, p.username, p.is_bot) == (7, "Аня", "К", "anya", False)


def test_reply_to_is_extracted() -> None:
    assert message_info(msg(reply_to=5), chat_id=10).reply_to == 5
    assert message_info(msg(), chat_id=10).reply_to is None


def test_media_message_without_text() -> None:
    m = message_info(msg(message="", media=photo_media()), chat_id=10)
    assert m.text == "" and m.media_type == "photo"


def test_plain_text_has_no_media() -> None:
    m = message_info(msg(), chat_id=10)
    assert m.media_type is None and m.media_meta == {}


def test_voice_has_duration() -> None:
    m = message_info(voice_msg(duration=7), 10)
    assert m.media_type == "voice"
    assert m.media_meta["duration"] == 7
    assert m.media_meta["size"] == 2048
    assert m.media_meta["mime_type"] == "audio/ogg"


def test_document_has_file_name() -> None:
    attrs: list[types.TypeDocumentAttribute] = [types.DocumentAttributeFilename(file_name="a.pdf")]
    m = message_info(msg(media=doc_media(attrs, mime_type="application/pdf")), 10)
    assert m.media_type == "document"
    assert m.media_meta["file_name"] == "a.pdf"


def test_audio_video_sticker_types() -> None:
    audio: list[types.TypeDocumentAttribute] = [
        types.DocumentAttributeAudio(duration=30, voice=False)
    ]
    video: list[types.TypeDocumentAttribute] = [
        types.DocumentAttributeVideo(duration=3, w=10, h=10)
    ]
    sticker: list[types.TypeDocumentAttribute] = [
        types.DocumentAttributeSticker(alt="x", stickerset=types.InputStickerSetEmpty())
    ]
    assert message_info(msg(media=doc_media(audio)), 10).media_type == "audio"
    assert message_info(msg(media=doc_media(video)), 10).media_type == "video"
    assert message_info(msg(media=doc_media(sticker)), 10).media_type == "sticker"


def test_other_media_types() -> None:
    geo = types.MessageMediaGeo(geo=types.GeoPointEmpty())
    contact = types.MessageMediaContact(
        phone_number="0", first_name="a", last_name="b", vcard="", user_id=1
    )
    web = types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1))
    assert message_info(msg(media=geo), 10).media_type == "geo"
    assert message_info(msg(media=contact), 10).media_type == "contact"
    assert message_info(msg(media=web), 10).media_type == "webpage"
    assert message_info(msg(media=types.MessageMediaUnsupported()), 10).media_type == "other"


def test_sender_from_id() -> None:
    m = message_info(msg(from_id=types.PeerUser(user_id=99)), chat_id=-5)
    assert m.sender_id == 99


def test_incoming_private_without_from_id_uses_chat_id() -> None:
    assert message_info(msg(), chat_id=10).sender_id == 10


def test_outgoing_sender_is_none() -> None:
    m = message_info(msg(out=True), chat_id=10)
    assert m.sender_id is None and m.is_outgoing


def test_date_and_ids() -> None:
    m = message_info(msg(), chat_id=10)
    assert (m.chat_id, m.message_id, m.date) == (10, 42, NOW)


def test_story_reply_has_no_reply_to() -> None:
    m = msg()
    m.reply_to = types.MessageReplyStoryHeader(peer=types.PeerUser(user_id=1), story_id=1)
    assert message_info(m, chat_id=10).reply_to is None
