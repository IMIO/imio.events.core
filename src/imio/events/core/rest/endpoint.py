# -*- coding: utf-8 -*-

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from imio.events.core.utils import expand_occurences
from imio.events.core.utils import get_start_date
from imio.smartweb.common.rest.search_filters import SearchFiltersHandler
from imio.smartweb.common.utils import is_log_active
from plone import api
from plone.memoize import ram
from plone.restapi.batching import HypermediaBatch
from plone.restapi.deserializer import parse_int
from plone.restapi.interfaces import ISerializeToJson
from plone.restapi.search.handler import SearchHandler
from plone.restapi.search.utils import unflatten_dotted_dict
from plone.restapi.services import Service
from zope.component import getMultiAdapter

import hashlib
import json
import logging
import pytz
import time

_brussels = pytz.timezone("Europe/Brussels")

logger = logging.getLogger("imio.events.core")

# Catalog window used by optimize_min_range.
#
# event_dates is a KeywordIndex whose keys are individual days. An open-ended
# `range: min` makes UnIndex.query_index do `index.values(lo)`, which
# materialises one persistent IITreeSet per indexed day above the lower bound
# and multiunions them all. Measured on production data (26.958 events):
# 18.409 ZODB object loads per query, 85% of them caused by ~21 events whose
# RRULE has neither UNTIL nor COUNT and whose occurrences reach year 2107.
# Closing the window brings that to 3.816 loads for a resultset verified
# identical UID by UID.
#
# The cost is paid on every miss of the RAM cache, on every thread, and is not
# reduced by the other criteria: the 'or' branch of query_index ignores the
# resultset, so a site filtering on its own agenda used to pay 17.552 loads for
# 595 events, now 2.311 (0,086s instead of 0,373s).
#
# The horizon is deliberately generous (2 years) while expand_occurences only
# emits occurrences up to 1 year ahead: it must not drop a far-off event that
# the Python filter would otherwise have kept. Verified on production data that
# no event has all its indexed days beyond this horizon.
MIN_RANGE_LOOKBACK_DAYS = 365
MIN_RANGE_HORIZON_DAYS = 730


class SearchFiltersGet(Service):
    """
    This is a temporary shortcut to calculate search-filters based on @events
    search results logic. We need to refactor & test (more) this module.
    """

    def reply(self):
        query = self.request.form.copy()
        if "metadata_fields" not in query:
            return {}
        query = unflatten_dotted_dict(query)
        results = EventsEndpointHandler(self.context, self.request).search(query)
        UIDs = [item["UID"] for item in results["items"]]
        filters_query = {
            "UID": UIDs,
            "metadata_fields": ["category", "local_category", "topics"],
        }
        # SearchFiltersHandler reads the language from translated_in_<lang>
        filters_query.update(
            {k: v for k, v in query.items() if k.startswith("translated_in_")}
        )
        return SearchFiltersHandler(self.context, self.request).search(filters_query)


class EventsEndpointGet(Service):
    def reply(self):
        query = self.request.form.copy()
        query = unflatten_dotted_dict(query)
        return EventsEndpointHandler(self.context, self.request).search(query)


class EventsEndpointHandler(SearchHandler):

    def _cache_key(func, instance, query):
        query_str = json.dumps(
            query, sort_keys=True
        )  # Tri pour éviter les variations d'ordre
        query_hash = hashlib.md5(
            query_str.encode("utf-8")
        ).hexdigest()  # Hash MD5 pour éviter une clé trop longue
        return (query_hash, time.time() // 240)

    @ram.cache(_cache_key)
    def _perform_search(self, query):
        """Cette méthode effectue la recherche et l'expansion des occurrences avant le tri."""
        if "fullobjects" in query:
            del query["fullobjects"]
        fullobjects = False
        if query.get("UID", None):
            fullobjects = True

        query["portal_type"] = "imio.events.Event"
        query["review_state"] = "published"

        if "selected_agendas" in query:
            query["selected_agendas"] = sorted(
                set(self.get_cascading_agendas(query["selected_agendas"]))
            )

        self._constrain_query_by_path(query)
        query = self._parse_query(query)
        range_type = self.request.form.get("event_dates.range")
        if range_type == "min":
            self.optimize_min_range(query)
        elif range_type == "max":
            self.optimize_max_range(query)
        lazy_resultset = self.catalog.searchResults(**query)
        total = len(lazy_resultset)
        if is_log_active():
            logger.info(f"catalog returned {total} brains")

        if "metadata_fields" not in self.request.form:
            self.request.form["metadata_fields"] = []
        self.request.form["metadata_fields"] += [
            "container_uid",
            "recurrence",
            "whole_day",
            "first_start",
            "first_end",
            "open_end",
            "event_sponsors",
        ]
        self.request.form["b_size"] = max(total, 100)
        self.request.form["b_start"] = 0
        results = getMultiAdapter((lazy_resultset, self.request), ISerializeToJson)(
            fullobjects=fullobjects
        )
        expanded_occurrences = expand_occurences(
            results.get("items"),
            range_type,
            self.request.form.get("event_dates.query"),
        )
        return expanded_occurrences, range_type

    def search(self, query=None):
        if is_log_active():
            tps1 = time.time()
        if not query:
            return {"items": []}

        # parse_int raises BadRequest (400) instead of letting a bare int()
        # blow up with a 500: ZPublisher turns a duplicated query parameter
        # (?b_size=20&b_size=50) into a list, and a bogus one (?b_size=abc)
        # into an unconvertible string. This mirrors what plone.restapi does
        # for the same parameters.
        b_size = parse_int(query, "b_size", 20)
        b_start = parse_int(query, "b_start", 0)
        query.pop("b_size", None)
        query.pop("b_start", None)
        # Appel à la nouvelle méthode pour obtenir les résultats de la recherche avant le tri et l'expansion
        # expanded_occurrences, range_type, b_size, b_start = self._perform_search(query)
        expanded_occurrences, range_type = self._perform_search(query)
        sorted_occurrences = self.filter_and_sort_occurrences(
            expanded_occurrences, range_type
        )

        self.request.form["b_start"] = b_start
        self.request.form["b_size"] = b_size
        if len(expanded_occurrences) < b_size:
            self.request.form["b_size"] = str(len(expanded_occurrences))

        batch = HypermediaBatch(self.request, sorted_occurrences)

        results = {
            "@id": batch.canonical_url,
            "items_total": batch.items_total,
            "batching": batch.links if batch.links else None,
            "items": list(batch),
        }
        if is_log_active():
            tps2 = time.time()
            logger.info(f"search =====> query : {results['@id']}")
            logger.info(f"search =====> time (total) : {tps2 - tps1}")
        return results

    def get_cascading_agendas(self, initial_agenda):
        global_list = []

        def recursive_generator(agenda_UID):
            # obj est l'agenda
            obj = api.content.get(UID=agenda_UID)
            populating_agendas = [agenda_UID]
            global_list.append(agenda_UID)

            for rv in getattr(obj, "populating_agendas", []):
                if (
                    getattr(rv, "to_object", None)
                    and rv.to_object.UID() not in global_list
                ):
                    if api.content.get_state(rv.to_object) == "published":
                        populating_agendas.append(rv.to_object.UID())
                        global_list.append(rv.to_object.UID())
                        yield from recursive_generator(rv.to_object.UID())

            yield from populating_agendas

        return recursive_generator(initial_agenda)

    def optimize_min_range(self, query):
        # event_dates only indexes the start date, so a strict `>= now`
        # would drop long-running events that started in the past but are
        # still ongoing. Use a permissive lower bound (now - 365 days) to
        # let those through while keeping the catalog filter — without it,
        # the resultset balloons to all published events and the serializer
        # truncates future events. The Python filter in
        # filter_and_sort_occurrences refines precisely afterwards.
        # The upper bound keeps the catalog from walking the whole tail of the
        # event_dates index; see MIN_RANGE_HORIZON_DAYS.
        now = datetime.now(timezone.utc)
        lower_bound = now - timedelta(days=MIN_RANGE_LOOKBACK_DAYS)
        upper_bound = now + timedelta(days=MIN_RANGE_HORIZON_DAYS)
        query["event_dates"] = {
            "query": [lower_bound.isoformat(), upper_bound.isoformat()],
            "range": "min:max",
        }

    def optimize_max_range(self, query):
        now = datetime.now(timezone.utc)
        one_year_ago = now - timedelta(days=365)
        query["event_dates"] = {
            "query": [one_year_ago.isoformat(), now.isoformat()],
            "range": "min:max",
        }

    def filter_and_sort_occurrences(self, occurrences, range_type):
        if not range_type:
            return occurrences

        current_date = datetime.now(timezone.utc)
        if is_log_active():
            logger.warning(f"Occurrences before filtering: {len(occurrences)}")
        filter_func = {
            "min": lambda occ: self._matches_min_range(occ, current_date),
            "max": lambda occ: datetime.fromisoformat(occ["end"]) < current_date
            or (
                datetime.fromisoformat(occ["start"])
                <= current_date
                <= datetime.fromisoformat(occ["end"])
            ),
            "min:max": lambda occ: self.is_within_range(occ),
        }.get(range_type, lambda occ: True)

        if is_log_active():
            # DEBUG : log all events occurrences that not conserved (excluded)
            excluded_occurrences = []
            filtered_occurrences = []
            for occ in occurrences:
                logger.warning(
                    "{} {} {}".format(occ["title"], occ["start"], occ["end"])
                )
                if filter_func(occ):
                    filtered_occurrences.append(occ)
                else:
                    excluded_occurrences.append(occ)

            if excluded_occurrences:
                logger.warning(
                    f"=====> Événements exclus ({range_type}): {excluded_occurrences}"
                )
            sorted_occurrences = sorted(
                filtered_occurrences, key=get_start_date, reverse=(range_type == "max")
            )
            logger.warning(f"Occurrences after filtering: {len(sorted_occurrences)}")
            return sorted_occurrences
        else:
            sorted_occurrences = sorted(
                filter(filter_func, occurrences),
                key=get_start_date,
                reverse=(range_type == "max"),
            )
            return sorted_occurrences

    def _matches_min_range(self, occurrence, current_date):
        start = datetime.fromisoformat(occurrence["start"])
        if start >= current_date:
            return True
        # Event has started. open_end events have no defined end and are
        # considered ongoing indefinitely once started.
        if occurrence.get("open_end"):
            return True
        return current_date <= datetime.fromisoformat(occurrence["end"])

    def is_within_range(self, occurrence):
        min_date, max_date = self.request.form.get("event_dates.query", [None, None])
        if min_date and max_date:
            parsed_min = datetime.fromisoformat(min_date)
            parsed_max = datetime.fromisoformat(max_date)
            min_date = (
                parsed_min.astimezone(_brussels)
                if parsed_min.tzinfo
                else _brussels.localize(parsed_min)
            )
            max_date = (
                parsed_max.astimezone(_brussels)
                if parsed_max.tzinfo
                else _brussels.localize(parsed_max)
            ).replace(hour=23, minute=59, second=59)
            start_date = datetime.fromisoformat(occurrence["start"])
            end_date = datetime.fromisoformat(occurrence["end"])
            return (
                (min_date <= start_date <= max_date)
                or (start_date <= min_date and end_date >= min_date)
                or (start_date <= max_date and end_date >= max_date)
            )
        return True
