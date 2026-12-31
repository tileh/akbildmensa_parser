import unittest
from datetime import date, timedelta
from unittest.mock import patch
from xml.etree import ElementTree

from main import InvalidMenuDateError, Parser


class ClosedDayTest(unittest.TestCase):
    def parse_week(self, html):
        monday = date(2026, 11, 2)
        parser = Parser()
        with patch("main.requests.get") as get, patch.object(
            parser, "_calculate_week_start_date", return_value=monday
        ):
            get.return_value.content = html
            xml = parser.generate_feed(monday)

        root = ElementTree.fromstring(xml)
        return {day.get("date"): day for day in root.findall(".//{*}day")}

    def test_explicit_closures_only(self):
        days = self.parse_week("""
            <h2>Menüplan</h2>
            <p>Wochenteller</p>
            <ul><li><p>Gulasch</p></li></ul>
            <p>Montag – <strong>GESCHLOSSEN</strong></p>
            <p>Dienstag</p>
            <ul><li><p>Suppe (vegan)</p></li></ul>
            <p>Mittwoch</p>
            <p>Speiseplan folgt</p>
            <p>Donnerstag</p>
            <p>Die Mensa ist geschlossen.</p>
            <p>Freitag: geschlossen</p>
        """)

        for day in ("2026-11-02", "2026-11-05", "2026-11-06"):
            with self.subTest(day=day):
                self.assertIn(day, days)
                self.assertIsNotNone(days[day].find("{*}closed"))
                self.assertEqual(days[day].findall("{*}category"), [])

        self.assertNotIn("2026-11-04", days)
        meals = days["2026-11-03"].findall(".//{*}meal/{*}name")
        self.assertEqual({meal.text for meal in meals}, {"Suppe", "Gulasch"})

    def test_closure_notices_in_weekday_content(self):
        days = self.parse_week("""
            <h2>Menüplan</h2>
            <p>Montag</p>
            <p>Die Mensa ist nicht  geschlossen.</p>
            <p>Dienstag</p>
            <p>Nicht <strong>geschlossen</strong></p>
            <p>Mittwoch</p>
            <ul><li><p>Geschlossen</p></li></ul>
            <p>Donnerstag</p>
            <p>Feiertag</p>
            <p>Die Mensa bleibt geschlossen.</p>
            <p>Freitag</p>
            <h2>Öffnungszeiten</h2>
            <p>Am Wochenende geschlossen.</p>
        """)

        for day in ("2026-11-02", "2026-11-03", "2026-11-06"):
            with self.subTest(day=day):
                self.assertNotIn(day, days)
        for day in ("2026-11-04", "2026-11-05"):
            with self.subTest(day=day):
                self.assertIn(day, days)
                self.assertIsNotNone(days[day].find("{*}closed"))
                self.assertEqual(days[day].findall("{*}category"), [])

    def test_skipped_heading_does_not_move_a_closure(self):
        days = self.parse_week("""
            <h2>Menüplan</h2>
            <p>Montag</p>
            <ul><li><p>Suppe (vegan)</p></li></ul>
            <strong>Mittwoch: geschlossen</strong>
            <p>Freitag</p>
            <ul><li><p>Pasta</p></li></ul>
        """)

        self.assertEqual(set(days), {"2026-11-02", "2026-11-04", "2026-11-06"})
        self.assertIsNotNone(days["2026-11-04"].find("{*}closed"))

    def test_holiday_notice_without_monday(self):
        days = self.parse_week("""
            <h2>Menüplan</h2>
            <p>Mittwoch 23.12.</p>
            <ul><li><p>Frittatensuppe</p></li></ul>
            <p>Wir machen Weihnachtspause</p>
            <p>Von <strong>24.12.-10.1.2027</strong> sind wir im Weihnachtsurlaub.</p>
            <p>Ab Montag sind wir wieder da.</p>
        """)

        start = date(2026, 12, 24)
        self.assertEqual(set(days), {
            (start + timedelta(days=i)).isoformat() for i in range(18)
        })
        for day in days.values():
            self.assertIsNotNone(day.find("{*}closed"))
            self.assertEqual(day.findall("{*}category"), [])

    def test_no_closure_inferred_from_missing_menu(self):
        with self.assertRaises(InvalidMenuDateError):
            self.parse_week("""
                <h2>Menüplan</h2>
                <p>Speiseplan folgt</p>
                <h2>Öffnungszeiten</h2>
                <p>Von 24.12.-10.1.2027 sind wir im Weihnachtsurlaub.</p>
            """)
