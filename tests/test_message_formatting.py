"""Разметка сохраняет данные, экранирование и лимиты Telegram."""

from html.parser import HTMLParser
import unittest

import _support  # noqa: F401
from investment_journal.message_formatting import message_parts
from investment_journal.portfolio_formatting import text_units


class MessageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.text = [], ""

    def handle_starttag(self, tag, attrs):
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack.pop() == tag

    def handle_data(self, data):
        self.text += data


class MessageFormattingTests(unittest.TestCase):
    def test_headers_values_and_commands_escape_external_text(self):
        parts = message_parts('Портфель <test>\nСумма — 100 & 200\nРиски\n• <b>внешний текст</b>\nИстория · /stocks история')
        rendered = "".join(parts)
        self.assertIn('<b>Портфель &lt;test&gt;</b>', rendered)
        self.assertIn('<b>100 &amp; 200</b>', rendered)
        self.assertIn('<code>/stocks история</code>', rendered)
        self.assertIn('&lt;b&gt;внешний текст&lt;/b&gt;', rendered)

    def test_each_part_has_balanced_tags_and_utf16_limit(self):
        text = 'Заголовок\nРиски\n' + ('😀 & < > ' * 60) + '\nСтоимость — ' + 'x' * 250
        parts = message_parts(text, limit=80)
        self.assertGreater(len(parts), 1)
        for part in parts:
            parser = MessageParser()
            parser.feed(part)
            self.assertEqual(parser.stack, [])
            self.assertLessEqual(text_units(parser.text), 80)

    def test_empty_message_and_heading_control(self):
        self.assertEqual(message_parts(''), [''])
        self.assertEqual(message_parts('Текст', title=False), ['Текст'])
