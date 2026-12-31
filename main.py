import logging
import os
import re
from datetime import date, timedelta

import dateparser
import requests
from bs4 import BeautifulSoup, Tag
from pyopenmensa.feed import LazyBuilder

logging.basicConfig(format="%(asctime)s %(levelname)s: %(message)s", level=logging.INFO)
log = logging.getLogger("ak")


german_weekdays = {
    0: "Montag",
    1: "Dienstag",
    2: "Mittwoch",
    3: "Donnerstag",
    4: "Freitag",
    5: "Samstag",
    6: "Sonntag",
}

MENSA_URL = "https://www.akbild.ac.at/de/universitaet/services/menueplan"

NON_VEGETERIAN = "Nicht Vegetarisch"
VEGETERIAN = "Vegetarisch"
VEGAN = "Vegan"

VEG_PRICE = 6.5
NON_VEG_PRICE = 7.5
WOCHENTELLER_PRICE = 9.0

class InvalidMenuDateError(ValueError):
    """Raised when the menu has no usable dates."""

class Parser:
    def generate_feed(self, fetch_date: date) -> str:
        r = requests.get(MENSA_URL)
        soup = BeautifulSoup(r.content, "html.parser")
        soup = self._unstir_the_soup(soup)
        feed = LazyBuilder()

        menuplan = soup.find(lambda tag: self._get_menuplan_tag(tag))

        monday_tag = menuplan.find_next_sibling(
            lambda tag: tag.name == "p" and re.match(
                rf"{german_weekdays[0]}\b", tag.get_text(" ", strip=True)
            )
        )
        if monday_tag is None:
            start, end = self._holiday_range(menuplan)
            for offset in range((end - start).days + 1):
                feed.setDayClosed(start + timedelta(days=offset))
            return feed.toXMLFeed()

        monday_date = self._calculate_week_start_date(fetch_date, menuplan)

        try:
            wochenteller = self._parse_wochenteller(menuplan)
        except AttributeError as e:
            wochenteller = None
            log.warning(f"Could not parse Wochenteller: {e}")

        weekday_contents = self._split_menu_per_weekday(monday_tag)

        for i, weekday_content in weekday_contents.items():
            current_date = monday_date + timedelta(days=i)
            current_date_str = current_date.strftime("%Y-%m-%d")

            try:
                menu = self._find_menu_in_current_weekday_content(weekday_content)
                meals = menu.find_all("li")
            except (AttributeError, ValueError):
                meals = []

            # A closure notice can also be the only item in the menu list.
            if len(meals) <= 1 and any(
                self._is_closure_notice(tag) for tag in (meals or weekday_content)
            ):
                feed.setDayClosed(current_date_str)
                continue
            if not meals:
                log.warning(f"Could not find menu for {current_date_str}")
                continue

            for meal in meals:
                name, category, allergenes = self._parse_mealname(meal.get_text())

                price = NON_VEG_PRICE if category == NON_VEGETERIAN else VEG_PRICE
                prices = {"student": price - 2, "other": price}

                feed.addMeal(
                    current_date_str, category, name, allergenes, prices=prices
                )

            # add wochenteller to each day
            if wochenteller:
                name, category, allergenes = self._parse_mealname(
                    wochenteller.get_text()
                )
                feed.addMeal(
                    current_date_str,
                    f"Wochenteller {category}",
                    name,
                    allergenes,
                    {"other": WOCHENTELLER_PRICE},
                )

        return feed.toXMLFeed()

    def _calculate_week_start_date(self, fetch_date, menuplan) -> date:
        """
        Tries to parse the week start date (Monday) from the menuplan.
        If it fails, it falls back to calculating the Monday of the fetch_date's week.
        """

        try:
            menu_period = menuplan.find_next_sibling("p").get_text()
            menu_period_start_date = menu_period.split("bis")[0].strip()
            parsed_start_date = dateparser.parse(
                menu_period_start_date, languages=["de"], date_formats=["%a, %d.%m"]
            ).date()

            # If the parsed date is more than 7 days in the future, it must likely belong to the previous year
            # For example, when you parse in January, the menuplan might still show "Mo, 15. Dezember bis Fr, 19. Dezember"
            # as the last menuplan of the previous year. In this case, we adjust the year accordingly.
            if parsed_start_date > fetch_date + timedelta(days=7):
                parsed_start_date = parsed_start_date.replace(year=fetch_date.year - 1)

            if parsed_start_date.weekday() != 0:
                raise InvalidMenuDateError(
                    f"Parsed start date is not a Monday: {parsed_start_date}"
                )

            monday_date = parsed_start_date
        except (AttributeError, TypeError, ValueError) as e:
            log.warning(
                f"Could not parse weekinfo string: {e}. Falling back to fetch_date."
            )
            monday_date = fetch_date - timedelta(days=fetch_date.weekday())
        return monday_date

    def _parse_wochenteller(self, menuplan: Tag) -> Tag:
        wochenteller_tag = menuplan.find_next_sibling(
            lambda tag: tag.name == "p" and "Wochenteller" in tag.get_text()
        )
        meal = wochenteller_tag.find_next_sibling().find("li")
        return meal

    @staticmethod
    def _is_closure_notice(tag: Tag) -> bool:
        words = re.findall(r"\w+", tag.get_text(" ").casefold())
        return "geschlossen" in words and "nicht" not in words

    @staticmethod
    def _holiday_range(menuplan: Tag) -> tuple[date, date]:
        # On holidays a notice can replace the week, e.g. "Von 24.12.-10.1.2027
        # sind wir im Weihnachtsurlaub". Only the end carries a year.
        for tag in menuplan.find_next_siblings():
            if tag.name == "h2":
                break
            match = re.search(
                r"\bvon\s+(\d{1,2})\.(\d{1,2})\.\s*[-–]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})"
                r"\s+sind\s+wir\s+im\s+\w*urlaub\b",
                tag.get_text(" ", strip=True),
                re.IGNORECASE,
            )
            if match:
                day, month, end_day, end_month, year = map(int, match.groups())
                start = date(year - 1 if month > end_month else year, month, day)
                end = date(year, end_month, end_day)
                if start <= end:
                    return start, end
        raise InvalidMenuDateError("No Monday heading or explicit holiday dates")

    def _find_menu_in_current_weekday_content(self, weekday_content: list[Tag]) -> Tag:
        for content in weekday_content:
            ul = content if content.name == "ul" else content.find("ul")
            if ul is None:
                continue

            if (li := ul.find("li")) is None:
                continue

            if li.find("p"):
                return ul

        raise ValueError("Could not find ul")

    def _parse_mealname(self, meal: str) -> tuple[str, str, list[str]]:
        # Remove non-breaking spaces and trim
        meal = meal.replace("\xa0", " ").strip()

        # Extract allergen list at the end, e.g., "A, C, G"
        allergen_match = re.search(r"\b([A-Z](?:,\s*[A-Z])*)\s*$", meal)
        allergenes = (
            allergen_match.group(1).replace(" ", "").split(",")
            if allergen_match
            else []
        )

        # Remove the allergen part from the meal string
        if allergen_match:
            meal = meal[: allergen_match.start()].strip()

        # Extract and remove category in parentheses, e.g., "(vegan)"
        category = NON_VEGETERIAN
        category_match = re.search(
            r"\((vegan|vegetarisch|vegan/vegetarisch)\)", meal, re.IGNORECASE
        )
        if category_match:
            label = category_match.group(1).lower()
            category = VEGAN if label.startswith("vegan") else VEGETERIAN
            meal = re.sub(
                r"\s*\(.*?\)", "", meal
            ).strip()  # Remove the category from the meal name

        return meal, category, allergenes

    def _split_menu_per_weekday(self, tag: Tag) -> dict[int, list[Tag]]:
        # A heading can be the only closure notice, and some days may be absent.
        result = {0: [tag]}
        current_day = 0
        weekdays = {name: i for i, name in german_weekdays.items()}
        for sibling in tag.find_next_siblings():
            if sibling.name == "h2":
                break  # Do not attach notices from the next section to the last day.
            if sibling.name not in ("ul", "ol"):
                heading = re.match(r"\w+", sibling.get_text(" ", strip=True))
                if heading and heading[0] in weekdays:
                    current_day = weekdays[heading[0]]
            result.setdefault(current_day, []).append(sibling)
        return result

    def _get_menuplan_tag(self, currentTag: Tag) -> Tag:
        return currentTag.name == "h2" and "Menüplan" in currentTag.get_text()

    def _unstir_the_soup(self, soup):
        # remove <strong> and <p> tags that have no visible/text content
        for tag in soup.find_all(["strong", "p"]):
            if tag.get_text(strip=True):
                continue
            else:
                tag.decompose()
        # finally unwrap all divs
        for div in soup.find_all("div"):
            div.unwrap()

        return soup


if __name__ == "__main__":
    log.info("Running parser")
    os.makedirs("feed", exist_ok=True)

    fetch_date = date.today()
    # If today is Saturday or Sunday, use the next Monday
    if fetch_date.weekday() >= 5:
        fetch_date += timedelta(days=(7 - fetch_date.weekday()))

    feed = Parser().generate_feed(fetch_date)
    with open("feed/akbild.xml", "w", encoding="utf8", newline="\n") as f:
        f.write(feed)
