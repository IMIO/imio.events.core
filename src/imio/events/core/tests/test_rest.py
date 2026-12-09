# -*- coding: utf-8 -*-

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from freezegun import freeze_time
from imio.events.core.rest.endpoint import EventsEndpointHandler
from imio.events.core.rest.endpoint import SearchFiltersGet
from imio.events.core.testing import IMIO_EVENTS_CORE_INTEGRATION_TESTING
from plone.app.testing import setRoles
from plone.app.testing import TEST_USER_ID
from plone.memoize.interfaces import ICacheChooser
from plone import api
from unittest.mock import patch
from z3c.relationfield.relation import RelationValue
from zExceptions import BadRequest
from zope.component import getUtility
from zope.intid.interfaces import IIntIds

import unittest

# def clear_search_cache(query):
#     cache_key = EventsEndpointHandler._cache_key("func", "instance", query)
#     cache = getUtility(ICacheChooser)(cache_key)
#     storage = cache.ramcache._getStorage()._data
#     del storage["imio.events.core.rest.endpoint.search"]


def clear_search_cache(query):
    # Générer la clé de cache correcte
    cache_key, _ = EventsEndpointHandler._cache_key(
        None, None, query
    )  # Ignorer `func` et `instance`

    # Récupérer l'instance de cache
    cache = getUtility(ICacheChooser)(cache_key)

    # Vérifier si la clé est présente et la supprimer proprement
    try:
        storage = cache.ramcache._getStorage()._data
        del storage["imio.events.core.rest.endpoint._perform_search"]
        # cache.ramcache.invalidate(cache_key)
    except KeyError:
        pass  # La clé n'existe pas, donc rien à faire


class RestFunctionalTest(unittest.TestCase):
    layer = IMIO_EVENTS_CORE_INTEGRATION_TESTING

    def setUp(self):
        self.request = self.layer["request"]
        self.portal = self.layer["portal"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        self.entity = api.content.create(
            container=self.portal,
            type="imio.events.Entity",
            id="entity",
        )
        self.agenda = api.content.create(
            container=self.entity,
            type="imio.events.Agenda",
            id="agenda",
        )

    def test_query(self):
        endpoint = EventsEndpointHandler(self.portal, self.request)
        # None query
        query = None
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 0)
        clear_search_cache(query)

    @freeze_time("2023-03-18")
    def test_get_events_from_agenda(self):
        event1 = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event1",
            title="Event 1",
        )
        event1.start = datetime(2023, 3, 27, 0, 0)
        event1.end = datetime(2023, 4, 27, 0, 0)
        event1.reindexObject()

        event2 = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event2",
            title="Event 2",
        )
        event2.start = datetime(2023, 3, 18, 0, 0)
        event2.end = datetime(2023, 3, 18, 23, 59)
        event2_nb_occurences = 3
        event2.recurrence = f"RRULE:FREQ=WEEKLY;COUNT={event2_nb_occurences}"
        event2.reindexObject()

        event3 = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event3",
            title="Event 3",
        )
        event3.start = datetime(2023, 3, 25, 0, 0)
        event3.end = datetime(2023, 3, 25, 23, 59)
        endpoint = EventsEndpointHandler(self.portal, self.request)
        query = {
            "b_size": 10,
            "b_start": 0,
        }

        # start in past , end in future
        event4 = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event4",
            title="Event 4",
        )
        event4.start = datetime(2023, 3, 1, 0, 0)
        event4.end = datetime(2023, 4, 27, 0, 0)
        event4.reindexObject()

        # All tests below are done to retrieve FUTURE events
        self.request.form["event_dates.range"] = "min"

        response = endpoint.search(query)
        items = response.get("items")
        # Assert private event are not presents
        self.assertEqual(len(items), 0)
        clear_search_cache(query)

        # Assert published event are presents
        api.content.transition(event1, "publish")
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 1)
        clear_search_cache(query)

        # Assert event that began in past and end in future are presents
        api.content.transition(event4, "publish")
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 2)
        api.content.transition(event4, "retract")
        clear_search_cache(query)

        # Assert events occurrences are presents
        api.content.transition(event2, "publish")
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 1 + event2_nb_occurences)
        clear_search_cache(query)

        # Assert passed event aren't get anymore (start_date and end_date are in the past)
        # But future occurrences of this event are kept
        event2.start = datetime(2023, 3, 16, 0, 0)
        event2.reindexObject()
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 4)
        clear_search_cache(query)

        event4.start = datetime(2023, 3, 1, 0, 0)
        event4.end = datetime(2023, 3, 29, 0, 0)
        event4.recurrence = "RRULE:FREQ=WEEKLY;COUNT=5"
        api.content.transition(event4, "publish")
        event4.reindexObject()
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 9)
        api.content.transition(event4, "retract")
        event4.reindexObject()
        clear_search_cache(query)

        # Assert first_start index was updated
        item = list(
            set([i.get("first_start") for i in items if i.get("title") == "Event 2"])
        )
        self.assertEqual(item[0], "2023-03-16T00:00:00")

        api.content.transition(event3, "publish")
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 5)
        clear_search_cache(query)

        # Assert list is sorted by start date
        format_str = "%Y-%m-%dT%H:%M:%S%z"
        dates = [datetime.strptime(i.get("start"), format_str) for i in items]
        self.assertEqual(min(dates), dates[0])
        self.assertEqual(max(dates), dates[-1])

    @freeze_time("2023-03-18")
    @patch("requests.post")
    def test_batching_events_from_agenda(self, m):
        event1 = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event1",
            title="Event 1",
        )
        event1.start = datetime(2023, 3, 27, 0, 0)
        event1.end = datetime(2023, 4, 27, 0, 0)
        event1.reindexObject()

        event2 = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event2",
            title="Event 2",
        )
        event2.start = datetime(2023, 3, 18, 0, 0)
        event2.end = datetime(2023, 3, 18, 23, 59)
        event2_nb_occurences = 3
        event2.recurrence = f"RRULE:FREQ=WEEKLY;COUNT={event2_nb_occurences}"
        event2.reindexObject()

        event3 = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event3",
            title="Event 3",
        )
        event3.start = datetime(2023, 3, 25, 0, 0)
        event3.end = datetime(2023, 3, 25, 23, 59)
        event3.reindexObject()
        endpoint = EventsEndpointHandler(self.portal, self.request)
        api.content.transition(event1, "publish")
        api.content.transition(event2, "publish")
        api.content.transition(event3, "publish")

        query = {
            "b_size": 10,
            "b_start": 0,
        }
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 5)
        clear_search_cache(query)

        query = {
            "b_size": 3,
            "b_start": 0,
        }
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 3)
        clear_search_cache(query)

        query = {
            "b_size": 3,
            "b_start": 3,
        }
        response = endpoint.search(query)
        items = response.get("items")
        self.assertEqual(len(items), 2)
        clear_search_cache(query)

    @freeze_time("2026-04-24")
    def test_ongoing_long_duration_event_retrieved_with_min_range(self):
        """Long-duration event (started months ago, ends months from now) must be
        returned for range=min even when event_dates index only has the start date
        (stale index scenario after upgrading the indexer)."""
        event = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="long_event",
            title="Long Duration Event",
        )
        event.start = datetime(2025, 6, 1, 0, 0)
        event.end = datetime(2026, 6, 30, 0, 0)
        event.reindexObject()
        api.content.transition(event, "publish")

        # Simulate stale event_dates index: only the original start date is indexed,
        # not all the intermediate days that the current indexer would produce.
        catalog = api.portal.get_tool("portal_catalog")
        brain = api.content.find(UID=event.UID())[0]
        rid = brain.getRID()
        idx = catalog._catalog.indexes["event_dates"]
        idx.unindex_object(rid)

        class _StaleIndexData:
            event_dates = ("2025-06-01",)

        idx.index_object(rid, _StaleIndexData())

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        # Pass event_dates in the query dict as the real endpoint does via
        # EventsEndpointGet.reply() → unflatten_dotted_dict(request.form.copy())
        query = {
            "b_size": 10,
            "b_start": 0,
            "event_dates": {"query": "2026-04-24", "range": "min"},
        }
        clear_search_cache({"event_dates": {"query": "2026-04-24", "range": "min"}})

        response = endpoint.search(query)
        items = response.get("items")
        titles = [i["title"] for i in items]
        self.assertIn("Long Duration Event", titles)

    @freeze_time("2026-04-24")
    def test_open_end_event_started_in_past_retrieved_with_min_range(self):
        """An open_end event has no defined end and must be considered ongoing
        once it has started. It must therefore be returned for range=min even
        when its explicit end date is in the past."""
        event = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="open_end_event",
            title="Open End Event",
        )
        # Start 10 days ago, end same day (open_end means the explicit end is meaningless)
        event.start = datetime(2026, 4, 14, 0, 0)
        event.end = datetime(2026, 4, 14, 0, 0)
        event.whole_day = True
        event.open_end = True
        event.reindexObject()
        api.content.transition(event, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        query = {"b_size": 10, "b_start": 0}

        response = endpoint.search(query)
        items = response.get("items")
        titles = [i["title"] for i in items]
        self.assertIn("Open End Event", titles)

    @freeze_time("2026-04-29")
    def test_min_range_does_not_truncate_future_events_when_many_published(self):
        """Regression: with sort_on=event_dates ASC, the catalog returns past
        events first. The previous code dropped event_dates from the catalog
        query (no date filter) and capped b_size to 400, so a large set of
        past events filled the slot before any future event made it through
        the Python filter. With the catalog filter restored and b_size tied
        to len(lazy_resultset), every future event must come back.
        """
        # 6 past events (would have filled the b_size cap under the old code
        # if it were lower; here we just verify nothing is dropped along the way).
        for i, start in enumerate(
            [
                datetime(2025, 1, 5),
                datetime(2025, 3, 10),
                datetime(2025, 6, 15),
                datetime(2025, 9, 20),
                datetime(2025, 12, 1),
                datetime(2026, 2, 14),
            ]
        ):
            evt = api.content.create(
                container=self.agenda,
                type="imio.events.Event",
                id=f"past_event_{i}",
                title=f"Past Event {i}",
            )
            evt.start = start
            evt.end = start + timedelta(hours=2)
            evt.reindexObject()
            api.content.transition(evt, "publish")

        # 2 future events
        for i, start in enumerate([datetime(2026, 7, 10), datetime(2026, 12, 25)]):
            evt = api.content.create(
                container=self.agenda,
                type="imio.events.Event",
                id=f"future_event_{i}",
                title=f"Future Event {i}",
            )
            evt.start = start
            evt.end = start + timedelta(hours=2)
            evt.reindexObject()
            api.content.transition(evt, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        self.request.form["sort_on"] = "event_dates"
        query = {"b_size": 100, "b_start": 0, "sort_on": "event_dates"}
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            del self.request.form["sort_on"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Future Event 0", titles)
        self.assertIn("Future Event 1", titles)
        # All past events ended hours after their start in 2025/early 2026, so
        # _matches_min_range must reject them.
        for i in range(6):
            self.assertNotIn(f"Past Event {i}", titles)

    @freeze_time("2026-04-29")
    def test_max_range_returns_only_past_events_descending(self):
        """range=max returns events whose end date is before now, sorted
        most-recent-first. Future-only events must not appear."""
        past_recent = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="past_recent",
            title="Past Recent",
        )
        past_recent.start = datetime(2026, 3, 1)
        past_recent.end = datetime(2026, 3, 1, 23, 59)
        past_recent.reindexObject()
        api.content.transition(past_recent, "publish")

        past_older = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="past_older",
            title="Past Older",
        )
        past_older.start = datetime(2025, 8, 1)
        past_older.end = datetime(2025, 8, 1, 23, 59)
        past_older.reindexObject()
        api.content.transition(past_older, "publish")

        future = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="future_only",
            title="Future Only",
        )
        future.start = datetime(2026, 7, 1)
        future.end = datetime(2026, 7, 1, 23, 59)
        future.reindexObject()
        api.content.transition(future, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "max"
        query = {"b_size": 10, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Past Recent", titles)
        self.assertIn("Past Older", titles)
        self.assertNotIn("Future Only", titles)
        # Descending sort: most recent past comes first
        self.assertLess(titles.index("Past Recent"), titles.index("Past Older"))

    @freeze_time("2026-04-29")
    def test_max_range_includes_ongoing_event(self):
        """The Python filter for range=max keeps events whose [start, end]
        bracket `now` (started in the past, not yet finished)."""
        ongoing = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="ongoing",
            title="Ongoing",
        )
        ongoing.start = datetime(2026, 1, 15)
        ongoing.end = datetime(2026, 12, 15)
        ongoing.reindexObject()
        api.content.transition(ongoing, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "max"
        query = {"b_size": 10, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Ongoing", titles)

    @freeze_time("2026-04-29")
    def test_min_max_range_keeps_event_inside_window(self):
        """range=min:max with a custom window keeps events whose start falls
        inside [min_date, max_date]."""
        inside = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="inside",
            title="Inside Window",
        )
        inside.start = datetime(2026, 6, 10)
        inside.end = datetime(2026, 6, 12)
        inside.reindexObject()
        api.content.transition(inside, "publish")

        outside = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="outside",
            title="Outside Window",
        )
        outside.start = datetime(2026, 9, 1)
        outside.end = datetime(2026, 9, 2)
        outside.reindexObject()
        api.content.transition(outside, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min:max"
        self.request.form["event_dates.query"] = ["2026-05-01", "2026-08-31"]
        query = {
            "b_size": 10,
            "b_start": 0,
            "event_dates": {
                "query": ["2026-05-01", "2026-08-31"],
                "range": "min:max",
            },
        }
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            del self.request.form["event_dates.query"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Inside Window", titles)
        self.assertNotIn("Outside Window", titles)

    @freeze_time("2026-04-29")
    def test_min_max_range_keeps_event_spanning_window(self):
        """An event that starts before the window and ends after it must
        still be returned (is_within_range branches 2 & 3)."""
        spanning = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="spanning",
            title="Spanning",
        )
        spanning.start = datetime(2026, 5, 1)
        spanning.end = datetime(2026, 9, 30)
        spanning.reindexObject()
        api.content.transition(spanning, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min:max"
        self.request.form["event_dates.query"] = ["2026-06-01", "2026-08-01"]
        query = {
            "b_size": 10,
            "b_start": 0,
            "event_dates": {
                "query": ["2026-06-01", "2026-08-01"],
                "range": "min:max",
            },
        }
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            del self.request.form["event_dates.query"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Spanning", titles)

    @freeze_time("2026-04-29")
    def test_no_range_type_returns_all_published_events_unfiltered(self):
        """Without event_dates.range, filter_and_sort_occurrences short-
        circuits and returns everything the catalog gave (no date filter,
        no sort)."""
        past = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="past_no_range",
            title="Past",
        )
        past.start = datetime(2025, 6, 1)
        past.end = datetime(2025, 6, 1, 23, 59)
        past.reindexObject()
        api.content.transition(past, "publish")

        future = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="future_no_range",
            title="Future",
        )
        future.start = datetime(2026, 8, 1)
        future.end = datetime(2026, 8, 1, 23, 59)
        future.reindexObject()
        api.content.transition(future, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        # No event_dates.range in request.form
        query = {"b_size": 10, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Past", titles)
        self.assertIn("Future", titles)

    @freeze_time("2026-04-29")
    def test_unpublished_events_are_excluded(self):
        """The catalog query forces review_state=published; private/draft
        events must never appear in @events results."""
        published = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="published",
            title="Published",
        )
        published.start = datetime(2026, 7, 1)
        published.end = datetime(2026, 7, 1, 23, 59)
        published.reindexObject()
        api.content.transition(published, "publish")

        private = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="private",
            title="Private",
        )
        private.start = datetime(2026, 7, 5)
        private.end = datetime(2026, 7, 5, 23, 59)
        private.reindexObject()
        # No transition → stays private

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        query = {"b_size": 10, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Published", titles)
        self.assertNotIn("Private", titles)

    @freeze_time("2026-04-29")
    def test_selected_agendas_cascade_via_populating_agendas(self):
        """An event published in agenda B must appear when querying agenda A
        if A has B in its populating_agendas relation. get_cascading_agendas
        walks that graph recursively."""
        secondary = api.content.create(
            container=self.entity,
            type="imio.events.Agenda",
            id="secondary_agenda",
        )
        # Agendas use one_state_workflow → already in "published" state on creation.

        # Wire main agenda to consume from secondary
        intids = getUtility(IIntIds)
        self.agenda.populating_agendas = [
            RelationValue(intids.getId(secondary)),
        ]
        self.agenda.reindexObject()

        evt_in_secondary = api.content.create(
            container=secondary,
            type="imio.events.Event",
            id="evt_secondary",
            title="From Secondary",
        )
        evt_in_secondary.start = datetime(2026, 7, 10)
        evt_in_secondary.end = datetime(2026, 7, 10, 23, 59)
        evt_in_secondary.reindexObject()
        api.content.transition(evt_in_secondary, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        query = {
            "b_size": 10,
            "b_start": 0,
            "selected_agendas": self.agenda.UID(),
        }
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("From Secondary", titles)

    @freeze_time("2026-04-29")
    def test_event_type_catalog_filter(self):
        """The event_type catalog index lets clients filter by event nature.
        Multiple values OR-combine at the catalog level."""
        evt_type_a = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="evt_type_a",
            title="Type A",
        )
        evt_type_a.start = datetime(2026, 7, 10)
        evt_type_a.end = datetime(2026, 7, 10, 23, 59)
        evt_type_a.event_type = "event-driven"
        evt_type_a.reindexObject()
        api.content.transition(evt_type_a, "publish")

        evt_type_b = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="evt_type_b",
            title="Type B",
        )
        evt_type_b.start = datetime(2026, 7, 12)
        evt_type_b.end = datetime(2026, 7, 12, 23, 59)
        evt_type_b.event_type = "courses"
        evt_type_b.reindexObject()
        api.content.transition(evt_type_b, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        query = {
            "b_size": 10,
            "b_start": 0,
            "event_type": "event-driven",
        }
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Type A", titles)
        self.assertNotIn("Type B", titles)

    @freeze_time("2026-04-29")
    def test_recurring_event_with_min_range_returns_future_occurrences_only(self):
        """A recurring event whose first start lies in the past must still
        emit its future occurrences. Past occurrences must be filtered out
        by _matches_min_range."""
        recurring = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="recurring",
            title="Weekly",
        )
        # First occurrence 2 weeks before now, then weekly for 6 occurrences.
        # With now=2026-04-29: occurrences at 2026-04-15, 2026-04-22 (past),
        # 2026-04-29 (today), 2026-05-06, 2026-05-13, 2026-05-20 (future).
        recurring.start = datetime(2026, 4, 15, 10, 0)
        recurring.end = datetime(2026, 4, 15, 12, 0)
        recurring.recurrence = "RRULE:FREQ=WEEKLY;COUNT=6"
        recurring.reindexObject()
        api.content.transition(recurring, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        query = {"b_size": 20, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        weekly_items = [i for i in response.get("items", []) if i["title"] == "Weekly"]
        # Today's occurrence is still ongoing (start <= now <= end fails since
        # end is 12:00 and freezegun is at 00:00, so start==today 10:00 >= now
        # 00:00 → True). 4 future ones expected: 04-29, 05-06, 05-13, 05-20.
        self.assertEqual(len(weekly_items), 4)

    @freeze_time("2026-05-13")
    def test_whole_day_event_with_same_start_end_returns_correct_dates(self):
        # Bug observé côté section (@sections/events/view.py) : un événement
        # whole_day 16/05 02:00 → 16/05 02:00 s'affiche du 15/05 au 17/05.
        # Ce test pin ce que l'API @events renvoie réellement pour ce cas,
        # afin de localiser si le bug est ici ou dans le consommateur.
        event = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="whole_day_same_start_end",
            title="Whole Day Same Start End",
        )
        event.start = datetime(2026, 5, 16, 2, 0)
        event.end = datetime(2026, 5, 16, 2, 0)
        event.whole_day = True
        event.reindexObject()
        api.content.transition(event, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        query = {"b_size": 10, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            clear_search_cache(query)

        items = [
            i
            for i in response.get("items", [])
            if i["title"] == "Whole Day Same Start End"
        ]
        self.assertEqual(len(items), 1, f"event not found in response: {response}")
        item = items[0]
        print(
            f"\nDIAG whole_day 16/05 02:00→02:00: "
            f"start={item.get('start')!r}, end={item.get('end')!r}"
        )
        # Expected: l'événement doit rester ancré au 16/05.
        # start doit être le 16/05 (pas le 15/05).
        self.assertIn(
            "2026-05-16",
            item["start"],
            f"start a glissé hors du 16/05: {item['start']!r}",
        )
        # end doit être start + 23h59m59s — donc encore le 16/05 (pas le 17/05).
        self.assertIn(
            "2026-05-16",
            item["end"],
            f"end a débordé au-delà du 16/05: {item['end']!r}",
        )

    @freeze_time("2026-04-29")
    def test_optimize_min_range_bounds_the_query_upper_end(self):
        """An unbounded `range: min` on the event_dates KeywordIndex forces
        UnIndex.query_index to load one persistent IITreeSet per indexed day
        above the lower bound — measured at 17.512 ZODB loads on production
        data, 85% of which come from ~21 events with unbounded RRULEs whose
        occurrences reach year 2107. optimize_min_range must therefore emit a
        closed `min:max` window so the catalog only walks the useful keys."""
        endpoint = EventsEndpointHandler(self.portal, self.request)
        query = {}

        endpoint.optimize_min_range(query)

        self.assertEqual(query["event_dates"]["range"], "min:max")
        lower, upper = query["event_dates"]["query"]
        now = datetime(2026, 4, 29, tzinfo=timezone.utc)
        self.assertEqual(datetime.fromisoformat(lower), now - timedelta(days=365))
        self.assertEqual(datetime.fromisoformat(upper), now + timedelta(days=730))

    @freeze_time("2026-04-29")
    def test_min_range_excludes_event_beyond_the_horizon(self):
        """Accepted trade-off of the closed window: an event whose dates all
        fall past the horizon is no longer returned by range=min. Verified on
        production data (26.958 events) that no event is in that situation —
        every event with far-future occurrences also has occurrences inside
        the window."""
        far_future = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="far_future",
            title="Far Future",
        )
        far_future.start = datetime(2035, 6, 1)
        far_future.end = datetime(2035, 6, 2)
        far_future.reindexObject()
        api.content.transition(far_future, "publish")

        soon = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="soon",
            title="Soon",
        )
        soon.start = datetime(2026, 6, 1)
        soon.end = datetime(2026, 6, 2)
        soon.reindexObject()
        api.content.transition(soon, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        query = {"b_size": 10, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        titles = [i["title"] for i in response.get("items", [])]
        self.assertIn("Soon", titles)
        self.assertNotIn("Far Future", titles)

    @freeze_time("2026-04-29")
    def test_min_range_keeps_event_with_unbounded_recurrence(self):
        """Regression guard for the closed window: the events that bloat the
        index are precisely those with an RRULE that has neither UNTIL nor
        COUNT (plone.event caps them at 1000 occurrences, spanning ~19 years).
        They must keep matching, since they do have occurrences inside the
        window."""
        forever = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="forever",
            title="Weekly Forever",
        )
        forever.start = datetime(2026, 4, 30, 10, 0)
        forever.end = datetime(2026, 4, 30, 12, 0)
        forever.recurrence = "RRULE:FREQ=WEEKLY"
        forever.reindexObject()
        api.content.transition(forever, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min"
        query = {"b_size": 200, "b_start": 0}
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            clear_search_cache(query)

        occurrences = [
            i for i in response.get("items", []) if i["title"] == "Weekly Forever"
        ]
        self.assertTrue(occurrences, "unbounded recurring event was dropped")
        # expand_occurences caps range=min at now + 365 days, so a weekly rule
        # yields one occurrence per week over that year.
        self.assertGreaterEqual(len(occurrences), 50)
        horizon = datetime(2026, 4, 29, tzinfo=timezone.utc) + timedelta(days=366)
        for occ in occurrences:
            self.assertLess(datetime.fromisoformat(occ["start"]), horizon)

    @freeze_time("2026-10-23 10:00:00")
    def test_min_max_range_keeps_recurring_event_started_over_a_year_ago(self):
        """range=min:max (the "this weekend" filter) must expand the
        occurrences inside the asked window, not inside the year that follows
        the first date of the event."""
        daily = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="daily",
            title="Daily Since Last Year",
        )
        daily.start = datetime(2025, 10, 20, 10, 0)
        daily.end = datetime(2025, 10, 20, 12, 0)
        daily.recurrence = "RRULE:FREQ=DAILY;UNTIL=20261231T000000"
        daily.reindexObject()
        api.content.transition(daily, "publish")

        endpoint = EventsEndpointHandler(self.portal, self.request)
        self.request.form["event_dates.range"] = "min:max"
        self.request.form["event_dates.query"] = ["2026-10-24", "2026-10-25"]
        query = {
            "b_size": 10,
            "b_start": 0,
            "event_dates": {
                "query": ["2026-10-24", "2026-10-25"],
                "range": "min:max",
            },
        }
        try:
            response = endpoint.search(query)
        finally:
            del self.request.form["event_dates.range"]
            del self.request.form["event_dates.query"]
            clear_search_cache(query)

        starts = [i["start"][:10] for i in response.get("items", [])]
        self.assertEqual(starts, ["2026-10-24", "2026-10-25"])

    def test_search_with_duplicated_batch_params(self):
        """A duplicated query parameter (``?b_size=20&b_size=50``) is turned
        into a list by ZPublisher (HTTPRequest.processInputs). Batch params
        must be validated instead of being fed to a bare ``int()``, which used
        to raise TypeError and log a 500 in the SiteErrorLog."""
        endpoint = EventsEndpointHandler(self.portal, self.request)
        with self.assertRaises(BadRequest):
            endpoint.search({"b_size": ["20", "50"], "b_start": 0})
        with self.assertRaises(BadRequest):
            endpoint.search({"b_size": 10, "b_start": ["0", "10"]})

    def test_search_with_non_integer_batch_params(self):
        endpoint = EventsEndpointHandler(self.portal, self.request)
        with self.assertRaises(BadRequest):
            endpoint.search({"b_size": "abc", "b_start": 0})
        with self.assertRaises(BadRequest):
            endpoint.search({"b_size": 10, "b_start": "abc"})

    def test_search_filters_local_category_in_requested_language(self):
        """Smartweb sites send translated_in_<lang> to @search-filters: the
        local category filter must be titled in that language (SUP-58106)."""
        self.entity.local_categories = [
            {"fr": "Balade", "nl": "Wandeling", "de": "Wanderung", "en": "Walk"},
        ]
        event = api.content.create(
            container=self.agenda,
            type="imio.events.Event",
            id="event",
            title="Event",
            title_de="Veranstaltung",
            local_category="Balade",
        )
        event.start = datetime(2026, 7, 1)
        event.end = datetime(2026, 7, 1, 23, 59)
        event.reindexObject()
        api.content.transition(event, "publish")

        self.request.form.update(
            {
                "selected_agendas": self.agenda.UID(),
                "translated_in_de": "1",
                "metadata_fields": ["UID", "local_category"],
            }
        )
        service = SearchFiltersGet()
        service.context = self.agenda
        service.request = self.request
        try:
            response = service.reply()
        finally:
            clear_search_cache({})

        self.assertEqual(
            response["local_category"], [{"token": "Balade", "title": "Wanderung"}]
        )
