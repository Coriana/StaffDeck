from app.db.models import Message
from app.session.message_visibility import visible_message_content, visible_message_rows


def _message(
    message_id: str,
    role: str,
    content: str,
    metadata: dict | None = None,
) -> Message:
    return Message(
        id=message_id,
        tenant_id="tenant_demo",
        session_id="session_team",
        role=role,
        content=content,
        metadata_json=metadata or {},
    )


def test_legacy_team_prompt_is_projected_back_to_the_original_user_message() -> None:
    row = _message(
        "msg_user",
        "user",
        (
            "You lead the Growth team.\n"
            "Team roster:\n- agent_worker\n"
            "Human needs:Help me with the competition\n"
            "The only way to send a task is to return JSON."
        ),
        {"interaction_mode": "team_tl"},
    )

    assert visible_message_content(row) == "Help me with the competition"


def test_internal_repair_turn_and_its_assistant_reply_are_hidden() -> None:
    visible_user = _message("msg_visible", "user", "Help me with the competition")
    internal_user = _message(
        "msg_internal",
        "user",
        "System Hints:Please retry",
        {"interaction_mode": "team_tl", "message_visibility": "internal"},
    )
    internal_reply = _message(
        "msg_internal_reply",
        "assistant",
        "Internal format fixes",
        {"user_message_id": internal_user.id},
    )
    visible_reply = _message(
        "msg_visible_reply",
        "assistant",
        "It’s already been processed",
        {"user_message_id": visible_user.id},
    )

    assert visible_message_rows(
        [visible_user, internal_user, internal_reply, visible_reply]
    ) == [visible_user, visible_reply]


def test_legacy_repair_prompt_is_hidden_without_new_visibility_metadata() -> None:
    internal_user = _message(
        "msg_legacy_internal",
        "user",
        (
            "You lead the Growth team.\nHuman needs:Help me with the competition\n"
            "System reminder: The last reply lacked the required ```json task block, so no tasks were created."
        ),
        {"interaction_mode": "team_tl"},
    )
    internal_reply = _message(
        "msg_legacy_reply",
        "assistant",
        "Retry Internal Response",
        {"turn_id": internal_user.id},
    )

    assert visible_message_rows([internal_user, internal_reply]) == []
