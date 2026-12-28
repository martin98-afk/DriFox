from plugins.conversation_engine.core.conversation.message_content import normalize_message


def test_hook_migration_with_ordinary_markup_before_hook():
    content = '<div>example</div>\n<system-reminder>\n<pre-user-message-hook>note</pre-user-message-hook>\n</system-reminder>'
    message = {'role': 'assistant', 'content': content}
    assert normalize_message(message)['_hook_event'] == 'pre-user-message-hook'
    assert message['_hook_event'] == 'pre-user-message-hook'


def test_hook_migration_in_multimodal_text_block():
    image = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,xx'}}
    block = {'type': 'text', 'text': '<system-reminder><session-start-hook>note</session-start-hook></system-reminder>'}
    message = {'role': 'user', 'content': [image, block]}
    assert normalize_message(message)['_hook_event'] == 'session-start-hook'


def test_ordinary_markup_does_not_create_hook_metadata():
    content = '<div><pre-user-message-hook>example</pre-user-message-hook></div>'
    message = {'role': 'assistant', 'content': content}
    assert normalize_message(message) == message
    assert '_hook_event' not in message
