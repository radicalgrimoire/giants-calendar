import json
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from icalendar import Calendar, Event

import generate_calendar
import save_snapshot
from count_games_by_opponent import count_games
from generate_calendar import JST, select_games
from import_npb_schedule import build_event, merge_npb_events
from weekend_away_games import select_games as select_away_games


def google_event(
    uid: str = "google-test",
    hour: int | None = 18,
    summary: str = "Chunichi @ Yomiuri",
) -> Event:
    event = Event()
    event.add("UID", uid)
    event.add("DTSTAMP", datetime(2026, 11, 1, tzinfo=timezone.utc))
    start = date(2027, 3, 26) if hour is None else datetime(2027, 3, 26, hour, tzinfo=JST)
    event.add("DTSTART", start)
    event.add("DTEND", start + (timedelta(days=1) if hour is None else timedelta(hours=3)))
    event.add("SUMMARY", summary)
    return event


def npb_event(*, start_at: str | None = None, scored: bool = False) -> Event:
    game = {"date": "2027-03-26", "home": "Yomiuri", "away": "Chunichi"}
    if start_at is not None:
        game["start_at"] = start_at
    if scored:
        game.update({"home_score": 4, "away_score": 2})
    return build_event(game)


def events_by_uid(*events: Event) -> dict[str, Event]:
    return {str(event["UID"]): event for event in events}


class CalendarSelectionTests(unittest.TestCase):
    def test_snapshot_keeps_npb_and_google_entries(self):
        npb = npb_event()
        google = google_event()
        merged = save_snapshot.merge_source_events([google], events_by_uid(npb))
        self.assertEqual(set(merged), {str(npb["UID"]), str(google["UID"])})
        self.assertNotIsInstance(merged[str(npb["UID"])].decoded("DTSTART"), datetime)

    def test_timed_game_wins_over_all_day(self):
        npb = npb_event()
        google = google_event()
        self.assertEqual(list(select_games(events_by_uid(npb, google))), [str(google["UID"])])

    def test_selected_google_game_retains_npb_venue(self):
        npb = npb_event()
        npb.add("LOCATION", "official venue")
        google = google_event()
        selected = select_games(events_by_uid(npb, google))
        self.assertEqual(str(selected["google-test"]["LOCATION"]), "official venue")
        output = generate_calendar.build_calendar(list(selected.values()), 2027, {})
        event = next(item for item in output.walk() if item.name == "VEVENT")
        self.assertEqual(str(event["LOCATION"]), "official venue")
        output_override = generate_calendar.build_calendar(
            list(selected.values()), 2027, {date(2027, 3, 26): "local override"}
        )
        event_override = next(item for item in output_override.walk() if item.name == "VEVENT")
        self.assertEqual(str(event_override["LOCATION"]), "local override")

    def test_known_official_home_venue_keeps_full_address(self):
        for home in ("Yomiuri", "読売ジャイアンツ"):
            for source in ("X-GIANTS-CALENDAR-OFFICIAL-LOCATION", "X-GIANTS-CALENDAR-NPB-LOCATION"):
                with self.subTest(home=home, source=source):
                    game = google_event(summary=f"Chunichi @ {home}")
                    game.add("LOCATION", "東京ドーム")
                    game.add(source, "true")
                    output = generate_calendar.build_calendar([game], 2027, {})
                    event = output.walk("VEVENT")[0]
                    self.assertEqual(str(event["LOCATION"]), generate_calendar.HOME_STADIUMS["Yomiuri"])

    def test_official_other_or_detailed_venue_is_preserved(self):
        for venue in ("別の球場", "東京ドーム, 詳細な住所"):
            with self.subTest(venue=venue):
                game = google_event()
                game.add("LOCATION", venue)
                game.add("X-GIANTS-CALENDAR-OFFICIAL-LOCATION", "true")
                output = generate_calendar.build_calendar([game], 2027, {})
                self.assertEqual(str(output.walk("VEVENT")[0]["LOCATION"]), venue)
                output_override = generate_calendar.build_calendar(
                    [game], 2027, {date(2027, 3, 26): "local override"}
                )
                self.assertEqual(str(output_override.walk("VEVENT")[0]["LOCATION"]), "local override")

    def test_official_kyocera_alias_expands_only_for_orix_home_games(self):
        for home in ("Orix", "オリックス・バファローズ"):
            for venue in ("京セラD大阪", "京セラＤ大阪"):
                with self.subTest(home=home, venue=venue):
                    game = google_event(summary=f"Yomiuri @ {home}")
                    game.add("LOCATION", venue)
                    game.add("X-GIANTS-CALENDAR-SOURCE", "npb")
                    output = generate_calendar.build_calendar([game], 2027, {}).walk("VEVENT")[0]
                    self.assertEqual(str(output["LOCATION"]), generate_calendar.HOME_STADIUMS["Orix"])
        other_home = google_event(summary="Yomiuri @ Hanshin")
        other_home.add("LOCATION", "京セラD大阪")
        other_home.add("X-GIANTS-CALENDAR-SOURCE", "npb")
        output = generate_calendar.build_calendar([other_home], 2027, {}).walk("VEVENT")[0]
        self.assertEqual(str(output["LOCATION"]), "京セラD大阪")

    def test_official_mizuho_alias_expands_only_for_softbank_home_games(self):
        for home in ("SoftBank", "福岡ソフトバンクホークス"):
            with self.subTest(home=home):
                game = google_event(summary=f"Yomiuri @ {home}")
                game.add("LOCATION", "みずほPayPay")
                game.add("X-GIANTS-CALENDAR-SOURCE", "npb")
                output = generate_calendar.build_calendar([game], 2027, {}).walk("VEVENT")[0]
                self.assertEqual(str(output["LOCATION"]), generate_calendar.HOME_STADIUMS["SoftBank"])
        other_home = google_event(summary="Yomiuri @ Hanshin")
        other_home.add("LOCATION", "みずほPayPay")
        other_home.add("X-GIANTS-CALENDAR-SOURCE", "npb")
        output = generate_calendar.build_calendar([other_home], 2027, {}).walk("VEVENT")[0]
        self.assertEqual(str(output["LOCATION"]), "みずほPayPay")

    def test_scored_game_wins_over_timed_even_if_all_day(self):
        scored = google_event("result", None, "Chunichi (3) @ Yomiuri (5)")
        timed = npb_event(start_at="18:00")
        self.assertEqual(list(select_games(events_by_uid(scored, timed))), ["result"])

    def test_scored_npb_wins_over_scored_google_when_equally_timed(self):
        npb = npb_event(start_at="18:00", scored=True)
        google = google_event(summary="Chunichi (3) @ Yomiuri (5)")
        self.assertEqual(list(select_games(events_by_uid(google, npb))), [str(npb["UID"])])

    def test_aliases_are_normalized_and_reversed_matchups_are_distinct(self):
        npb = npb_event()
        google = google_event(summary="中日ドラゴンズ @ 読売ジャイアンツ")
        reverse = google_event("reverse", 18, "Yomiuri @ Chunichi")
        selected = select_games(events_by_uid(npb, google, reverse))
        self.assertEqual(set(selected), {"google-test", "reverse"})

    def test_unrecognized_titles_are_not_discarded(self):
        first = google_event("first", summary="unknown event")
        second = google_event("second", summary="unknown event")
        self.assertEqual(len(select_games(events_by_uid(first, second))), 2)

    def test_npb_reimport_keeps_google_and_existing_npb_results(self):
        npb = npb_event(start_at="17:00", scored=True)
        google = google_event()
        merged = merge_npb_events(events_by_uid(npb, google), [npb_event()])
        self.assertEqual(set(merged), {str(npb["UID"]), str(google["UID"])})
        self.assertEqual(merged[str(npb["UID"])].decoded("DTSTART").hour, 17)
        self.assertEqual(str(merged[str(npb["UID"])]["SUMMARY"]), "Chunichi (2) @ Yomiuri (4)")

    def test_preseason_marker_does_not_override_opening_day(self):
        game = google_event(summary="Chunichi (3) @ Yomiuri (5)")
        game.add("X-GIANTS-CALENDAR-GAME-TYPE", "preseason")
        output = generate_calendar.build_calendar([game], 2027, {}).walk("VEVENT")[0]
        self.assertEqual(str(output["SUMMARY"]), "vs 中日ドラゴンズ 1回戦")
        self.assertEqual(str(output["DESCRIPTION"]), "【ホーム主催試合】\n試合結果：G5 - D3 勝利")

    def test_preseason_does_not_count_as_interleague_or_regular_season(self):
        games = []
        for game_date, opponent in (
            ("2027-02-21", "Lotte"),
            ("2027-03-07", "Hanshin"),
            ("2027-04-02", "Hanshin"),
            ("2027-06-01", "Lotte"),
        ):
            game = build_event({"date": game_date, "home": "Yomiuri", "away": opponent})
            games.append(game)
        titles = [str(event["SUMMARY"]) for event in generate_calendar.build_calendar(games, 2027, {}).walk("VEVENT")]
        self.assertEqual(titles, [
            "【オープン戦】vs 千葉ロッテマリーンズ",
            "【オープン戦】vs 阪神タイガース",
            "vs 阪神タイガース 1回戦",
            "【交流戦】vs 千葉ロッテマリーンズ 1回戦",
        ])

    def test_scored_preseason_does_not_affect_season_end_or_cs(self):
        preseason = build_event({
            "date": "2027-03-07", "home": "Yomiuri", "away": "Hanshin",
            "home_score": 1, "away_score": 0,
        })
        games = [preseason]
        day = date(2027, 3, 26)
        for opponent in ("Hanshin", "Hiroshima", "Chunichi", "DeNA", "Yakult",
                         "SoftBank", "Nippon-Ham", "Lotte", "Rakuten", "Orix", "Seibu"):
            count = 3 if generate_calendar.TEAM_NAMES[opponent] in generate_calendar.PACIFIC_LEAGUE_TEAMS else 25
            for _ in range(count):
                games.append(build_event({
                    "date": day.isoformat(), "home": "Yomiuri", "away": opponent,
                    "home_score": 1, "away_score": 0,
                }))
                day += timedelta(days=1)
        season_end = generate_calendar.event_start(games[-1])
        self.assertEqual(generate_calendar.regular_season_end(games, date(2027, 3, 26)), season_end)
        games.append(build_event({"date": day.isoformat(), "home": "Yomiuri", "away": "Hanshin"}))
        titles = [str(event["SUMMARY"]) for event in generate_calendar.build_calendar(games, 2027, {}).walk("VEVENT")]
        self.assertIn("【オープン戦】", titles[0])
        self.assertIn("阪神タイガース 1回戦", titles[1])
        self.assertEqual(titles[-1], "【CS】vs 阪神タイガース 第1戦")

    def test_opening_day_is_regular_season_in_japan_time(self):
        game = build_event({"date": "2027-03-26", "home": "Yomiuri", "away": "Chunichi", "start_at": "00:30"})
        output = generate_calendar.build_calendar([game], 2027, {}).walk("VEVENT")[0]
        self.assertEqual(str(output["SUMMARY"]), "vs 中日ドラゴンズ 1回戦")

    def test_new_format_away_score_and_unplayed_game(self):
        away = google_event(summary="Yomiuri (2) @ DeNA (5)")
        away.add("DESCRIPTION", "既存の詳細")
        home = google_event("home")
        output = generate_calendar.build_calendar([away, home], 2027, {}).walk("VEVENT")
        self.assertEqual(str(output[0]["SUMMARY"]), "vs 横浜DeNAベイスターズ 1回戦")
        self.assertEqual(str(output[0]["DESCRIPTION"]), "【ビジター試合】\n試合結果：G2 - DB5 敗北\n\n既存の詳細")
        self.assertEqual(str(output[1]["DESCRIPTION"]), "【ホーム主催試合】")

    def test_new_format_draw_and_away_win(self):
        for summary, result in (
            ("Chunichi (0) @ Yomiuri (0)", "【ホーム主催試合】\n試合結果：G0 - D0 引き分け"),
            ("Yomiuri (3) @ Chunichi (1)", "【ビジター試合】\n試合結果：G3 - D1 勝利"),
        ):
            with self.subTest(summary=summary):
                output = generate_calendar.build_calendar([google_event(summary=summary)], 2027, {}).walk("VEVENT")[0]
                self.assertEqual(str(output["DESCRIPTION"]), result)
                self.assertEqual(str(output["SUMMARY"]), "vs 中日ドラゴンズ 1回戦")

    def test_legacy_year_keeps_title_result_and_starters(self):
        game = build_event({
            "date": "2026-04-03", "home": "Yomiuri", "away": "Chunichi",
            "home_score": 0, "away_score": 0,
        })
        game.add("X-GIANTS-CALENDAR-HOME-STARTER", "投手")
        output = generate_calendar.build_calendar([game], 2026, {}).walk("VEVENT")[0]
        self.assertEqual(str(output["SUMMARY"]), "読売ジャイアンツ vs 中日ドラゴンズ 1回戦 （0 - 0）")
        self.assertEqual(str(output["DESCRIPTION"]), "試合結果：G0 - D0 引き分け\n読売ジャイアンツ　（先発：投手）\n中日ドラゴンズ")

    def test_aggregation_supports_new_and_legacy_matchups(self):
        home = build_event({"date": "2027-03-26", "home": "Yomiuri", "away": "Chunichi"})
        away = build_event({"date": "2027-03-27", "home": "DeNA", "away": "Yomiuri"})
        away.add("LOCATION", "横浜スタジアム, 神奈川県横浜市")
        calendar = generate_calendar.build_calendar([home, away], 2027, {})
        legacy = google_event("legacy", summary="阪神タイガース vs 読売ジャイアンツ 1回戦")
        legacy.add("LOCATION", "埼玉県")
        calendar.add_component(legacy)
        counts = count_games(Calendar.from_ical(calendar.to_ical()), set())
        self.assertEqual(counts["中日ドラゴンズ"]["weekday"], 1)
        self.assertEqual(counts["横浜DeNAベイスターズ"]["weekend"], 1)
        self.assertEqual(counts["阪神タイガース"]["weekday"], 1)
        self.assertEqual(select_away_games(calendar), [
            (date(2027, 3, 26), "阪神タイガース"),
            (date(2027, 3, 27), "横浜DeNAベイスターズ"),
        ])

    def test_missing_or_invalid_opening_day_fails_for_games(self):
        game = google_event()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "openers.json"
            with patch.object(generate_calendar, "SEASON_OPENERS_PATH", path):
                for value in ({}, {"2027": "2028-03-26"}, {"2027": "invalid"}):
                    with self.subTest(value=value):
                        path.write_text(json.dumps(value), encoding="utf-8")
                        with self.assertRaisesRegex(ValueError, "開幕日"):
                            generate_calendar.build_calendar([game], 2027, {})

    def test_snapshot_to_games_and_calendar(self):
        npb = npb_event()
        google = google_event()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch.object(save_snapshot, "SNAPSHOT_DIRECTORY", root),
                patch.object(generate_calendar, "SNAPSHOT_DIRECTORY", root),
                patch.object(generate_calendar, "CANCELLATION_DIRECTORY", root),
                patch.object(generate_calendar, "GAMES_PATH", root / "games.json"),
            ):
                save_snapshot.save_snapshot([npb])
                save_snapshot.save_snapshot([google])
                snapshot = json.loads((root / "snapshot-giants-2027.json").read_text(encoding="utf-8"))
                self.assertEqual(len(snapshot["events"]), 2)
                games, calendar = generate_calendar.generate_calendar(2027)
                generate_calendar.save_games(games)
                records = json.loads((root / "games.json").read_text(encoding="utf-8"))
                self.assertEqual(len(records["events"]), 1)
                self.assertEqual(records["events"][0]["uid"], "google-test")
                output = Calendar.from_ical(calendar.to_ical())
                events = [event for event in output.walk() if event.name == "VEVENT"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].decoded("DTSTART"), datetime(2027, 3, 26, 18, tzinfo=JST))


if __name__ == "__main__":
    unittest.main()
