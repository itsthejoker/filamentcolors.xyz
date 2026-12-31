import colorsys
import secrets
import threading
from typing import Any, Callable, Optional, Tuple

from django.conf import settings
from django.core.paginator import EmptyPage, Paginator
from django.db.models import (
    Case,
    Count,
    F,
    FloatField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Lower
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render

from filamentcolors import (
    NAVBAR_MESSAGE,
    NAVBAR_MESSAGE_ALLOW_DISMISSAL,
    NAVBAR_MESSAGE_ID,
)
from filamentcolors import status as status_codes
from filamentcolors.colors import clamp
from filamentcolors.constants import COLLECTION_NAME_MAX_LENGTH
from filamentcolors.exceptions import UnknownSlugOrID
from filamentcolors.models import (
    DeadLink,
    GenericFilamentType,
    Manufacturer,
    Swatch,
    UserSubmittedTD,
)

have_visited_before_cookie = "f"
filament_type_settings_cookie = "show-types"
show_unavailable_cookie = "show-un"
mfr_blacklist_cookie = "mfr-blacklist"
show_delta_e_values_cookie = "show-delta-e-values"
number_of_colormatch_results_cookie = "number-of-colormatch-results"


def first_time_visitor(r: HttpRequest) -> bool:
    return False if r.COOKIES.get(have_visited_before_cookie) else True


def prep_request(
    r: HttpRequest, html: str, data: dict = None, *args: Any, **kwargs: Any
) -> HttpResponse:
    """
    Prepare the actual request for serving.

    This allows checking every request for whether a visitor is new or not
    and returning the welcome modal if necessary without having to remember
    to write it into every view.
    """
    if not data:
        data = {}

    if first_time_visitor(r):
        data |= {"launch_welcome_modal": True}

    # If we're returning a proper HTMX component, it will completely ignore
    # this template and just return the HTML we tell it to. If we're returning
    # a full page, we need to tell it which template to use.
    # TODO: There are a bunch of errors that say the htmx attribute doesn't
    #  exist. Figure out why. In the meantime, just do a check to see if the
    #  attribute is there, and if not, treat it like a full page load.
    if not hasattr(r, "htmx"):
        data |= {
            "base_template": "base.html",
        }
    else:
        if r.htmx and not r.htmx.history_restore_request:
            data |= {"base_template": "partial_base.html"}
        else:
            data |= {
                "base_template": "base.html",
            }
    if status := data.get("status_code"):
        kwargs.update({"status": status})
    response = render(r, html, context=data, *args, **kwargs)
    response = set_tasty_cookies(response)

    return response


def get_hsv(item):
    # This seems to work but I don't know why or how
    hexrgb = item.hex_color
    r, g, b = (int(hexrgb[i : i + 2], 16) / 255.0 for i in range(0, 5, 2))
    return colorsys.rgb_to_hsv(r, g, b)


def set_tasty_cookies(response) -> HttpResponse:
    year = 365 * 24 * 60 * 60
    # Yet another chromium bug that goes unfixed. Don't enable `secure=True` or it
    # will break chrome testing locally.
    # https://bugs.chromium.org/p/chromium/issues/detail?id=757472
    response.set_cookie(
        have_visited_before_cookie,
        "tasty_cookies",
        max_age=year,
        samesite="lax",
        secure=True,
    )
    return response


def build_data_dict(
    request: HttpRequest, library: bool = False, title: str = None, **kwargs
) -> dict:
    """
    This request requires rendering the base template, so perform all the queries
     needed to populate it.
    Here's what these keys are used for:

      manufacturers                  |   used to populate dropdown from navbar
      filament_types                 |   ...
      color_family                   |   ...
      settings_buttons               |   model objects that power the settings page
      search_prefill                 |   prepopulate the filter bar at top of page
      user_settings                  |   a dict pulled from the user's browser
      show_search_bar                |   a boolean or boolean-like; only show search
                                     |     bar on the library.
      title                          |   the title of the page in the browser
      navbar_message                 |   the text of an optional banner message
                                     |     or announcement at the top of the site.
      navbar_message_id              |   the ID of that particular message. Each
                                     |     message can be dismissed separately, so
                                     |     each one having its own ID is important.
      navbar_message_allow_dismissal |   whether the banner message can be dismissed.
      browser_console_message        |   for debugging. Pass a string in here to have
                                     |     it written as a JS console log in the browser.
      browser_console_message2       |   ...
      browser_console_message3       |   ...

    :param request: WSGIRequest
    :param library: bool
    :param title: str
    :return: dict
    """
    user_settings = get_settings_cookies(request)
    data = {
        "manufacturers": (
            Manufacturer.objects.exclude(
                id__in=(
                    Manufacturer.objects.annotate(
                        total_count=Count("swatch", distinct=True)
                    )
                    .filter(swatch__published=False)
                    .annotate(unpublished=Count("swatch", distinct=True))
                    .filter(Q(unpublished=F("total_count")))
                )
            )
            .exclude(id__in=Manufacturer.objects.filter(swatch__isnull=True))
            .order_by(Lower("name"))
            .annotate(
                available_swatch_count=Count(
                    "swatch",
                    filter=Q(swatch__published=True, swatch__replaced_by__isnull=True)
                    & Q(
                        Q(swatch__amazon_purchase_link__isnull=False)
                        | Q(swatch__mfr_purchase_link__isnull=False)
                    ),
                )
            )
            .annotate(
                unavailable_swatch_count=Count(
                    "swatch",
                    filter=Q(swatch__published=True, swatch__replaced_by__isnull=True)
                    & Q(swatch__amazon_purchase_link__isnull=True)
                    & Q(swatch__mfr_purchase_link__isnull=True),
                )
            )
        ),
        "published_count": Swatch.objects.filter(published=True).count(),
        "filament_types": GenericFilamentType.objects.order_by(Lower("name")),
        "color_family": Swatch.BASE_COLOR_OPTIONS,
        "settings_buttons": GenericFilamentType.objects.all(),
        "search_prefill": request.GET.get("q", ""),
        "user_settings": user_settings,
        "show_search_bar": library,
        "title": title or "FilamentColors",
        "navbar_message": NAVBAR_MESSAGE,
        "navbar_message_id": NAVBAR_MESSAGE_ID,
        "navbar_message_allow_dismissal": NAVBAR_MESSAGE_ALLOW_DISMISSAL,
        "browser_console_message": "",
        "browser_console_message2": "",
        "browser_console_message3": "",
        "FC_NO_MORE_CONSTANT": settings.FC_NO_MORE,
    }
    if data.get("navbar_message_id") in user_settings.get("hide_alert_ids"):
        # They've manually dismissed it, so remove the message. If we change the message
        # (and the corresponding ID) then it will display until they click the close
        # button again.
        del data["navbar_message"]

    if hasattr(request, "user"):
        if request.user.is_staff:
            data["deadlink_count"] = DeadLink.objects.count()

    data.update(**kwargs)
    data["mfrs_hidden"] = (
        data["manufacturers"].exclude(id__in=user_settings["mfr_whitelist"]).exists()
    )

    return data


def clean_collection_ids(ids: str) -> list[int]:
    # filter out bad input
    cleaned_ids = list()
    for item in ids.split(","):
        try:
            cleaned_ids.append(int(item))
        except ValueError:
            continue
    return cleaned_ids


def clean_collection_name(name: str | None) -> str:
    """Normalize a user-supplied collection name; empty means "use the default"."""
    return " ".join((name or "").split())[:COLLECTION_NAME_MAX_LENGTH].strip()


def debug_check_for_cookies(r: HttpRequest):
    type_settings = r.COOKIES.get(filament_type_settings_cookie)
    show_dc = r.COOKIES.get(show_unavailable_cookie)
    mfr_blacklist = r.COOKIES.get(mfr_blacklist_cookie)

    message = "Missing: "
    objs = []
    if not type_settings:
        objs.append("type_settings")
    if not show_dc:
        objs.append("show_dc")
    if not mfr_blacklist:
        objs.append("mfr_blacklist")
    if not objs:
        message = "all cookies accounted for"
    else:
        message = message + ", ".join(objs)
    return message


def get_settings_cookies(r: HttpRequest) -> dict:
    # both of these cookies are set by the javascript in the frontend.
    default_colormatch_count = 4
    navbar_alert_key = "hideNavbarAlert-"
    type_settings = r.COOKIES.get(filament_type_settings_cookie)
    show_dc = r.COOKIES.get(show_unavailable_cookie)
    mfr_blacklist = r.COOKIES.get(mfr_blacklist_cookie)
    show_delta_e_values = r.COOKIES.get(show_delta_e_values_cookie)
    number_of_colormatch_results = r.COOKIES.get(
        number_of_colormatch_results_cookie, default_colormatch_count
    )
    hide_alert_ids = [
        i[len(navbar_alert_key) :]
        for i in r.COOKIES.keys()
        if i.startswith(navbar_alert_key)
    ]

    if type_settings:
        # It will be in this format: `1-true_2-true_3-true_6-false_9-false_`
        # The number is the ID for the GenericFilamentType (PLA, ABS, etc.)
        # the goal is to identify whether the user wants to see that particular
        # type in the library view and what types to exclude when doing a
        # modified color wheel search.
        type_settings = type_settings.split("_")
        if type_settings[-1] == "":
            type_settings.pop()

        types = [x.split("-")[0] for x in type_settings if x.split("-")[1] == "true"]
        types = GenericFilamentType.objects.filter(id__in=types)
    else:
        types = GenericFilamentType.objects.all()

    if mfr_blacklist:
        # in this format: 1-2-3-12-5-8-
        mfr_blacklist = mfr_blacklist.split("-")
        if mfr_blacklist[-1] == "":
            mfr_blacklist.pop()
        mfr_blacklist_objects = Manufacturer.objects.all().exclude(id__in=mfr_blacklist)
    else:
        mfr_blacklist_objects = Manufacturer.objects.all()

    if number_of_colormatch_results:
        try:
            number_of_colormatch_results = int(number_of_colormatch_results)
            number_of_colormatch_results = clamp(number_of_colormatch_results, 3, 12)
        except ValueError:
            number_of_colormatch_results = default_colormatch_count
    else:
        number_of_colormatch_results = default_colormatch_count

    return {
        "types": types,
        "show_unavailable": True if show_dc == "true" else False,
        "mfr_whitelist": mfr_blacklist_objects,
        "show_delta_e_values": True if show_delta_e_values == "true" else False,
        "hide_alert_ids": hide_alert_ids,
        "number_of_colormatch_results": number_of_colormatch_results,
    }


def annotate_with_calculated_td(qs: QuerySet) -> QuerySet:
    """Handles the subquery math required to take an unknown number of
    user-submitted TDs and properly calculate the TD values.
    """
    user_tds_sum = (
        UserSubmittedTD.objects.filter(swatch=OuterRef("pk"))
        .values("swatch")
        .annotate(sum_td=Sum("td"))
        .values("sum_td")
    )
    user_tds_count = (
        UserSubmittedTD.objects.filter(swatch=OuterRef("pk"))
        .values("swatch")
        .annotate(count_td=Count("td"))
        .values("count_td")
    )

    return qs.annotate(
        user_tds_sum=Coalesce(
            Subquery(user_tds_sum, output_field=FloatField()),
            Value(0),
            output_field=FloatField(),
        ),
        user_tds_count=Coalesce(
            Subquery(user_tds_count, output_field=FloatField()),
            Value(0),
            output_field=FloatField(),
        ),
    ).annotate(
        calculated_td=Case(
            When(user_tds_count=0, then=F("td")),
            default=(F("td") + F("user_tds_sum")) / (1 + F("user_tds_count")),
            output_field=FloatField(),
        )
    )


def generate_custom_library(data: dict) -> bool:
    """
    Return a boolean based on whether we actually need to generate
    our own queryset to do matching from. The data here is from the user's
    cookies that they send with the request, and their personal settings
    for the site may be different from the way we natively want to render
    it. The checks verify that nothing has changed, so we need to return
    the inverse of that (for example, false to show that we don't need to
    take any further action).

    :param data: dict; the actual dict we'll use to build the templates.
    :return:
    """
    return not (
        len(data["user_settings"]["types"]) == GenericFilamentType.objects.count()
        and data["user_settings"]["show_unavailable"]
        and len(data["user_settings"]["mfr_whitelist"]) == Manufacturer.objects.count()
    )


def get_custom_library(data: dict) -> QuerySet:
    s = (
        Swatch.objects.filter(
            filament_type__parent_type__in=data["user_settings"]["types"],
            replaced_by__isnull=True,
        )
        .select_related("manufacturer")
        .prefetch_related("filament_type")
    )
    if data["user_settings"]["show_unavailable"] is False and not data.get(
        "show_unavailable_anyway"
    ):
        s = s.exclude(amazon_purchase_link__isnull=True, mfr_purchase_link__isnull=True)

    return s.filter(
        manufacturer__in=data["user_settings"]["mfr_whitelist"], published=True
    )


def get_swatches(data: dict, force_all: bool = False) -> QuerySet:
    # `force_all` is for when we want a swatch to be findable even if the user's
    # settings would normally exclude it. An example is for the swatch detail
    # page, where we want to load the swatch as long as it's published. What if
    # they get sent a link to a filament they've disabled the type for? The page
    # should still load, yanno.
    if generate_custom_library(data) and not force_all:
        queryset = get_custom_library(data)
    else:
        filters = {"published": True}
        if not force_all:
            filters |= {"replaced_by__isnull": True}
        queryset = (
            Swatch.objects.filter(**filters)
            .select_related("manufacturer")
            .prefetch_related("filament_type")
        )
    queryset = annotate_with_calculated_td(queryset)
    return queryset


class ErrorStatusResponse(HttpResponse):
    def __init__(self, status: int = None) -> None:
        super().__init__()
        self.status_code = status
        self._reason_phrase = status_codes.reasons.get(status, "Unknown Status Code")


def is_infinite_scroll_request(request: HttpRequest) -> bool:
    return bool(request.headers.get("X-Infinite-Scroll", False))


def is_searchbar_request(request: HttpRequest) -> bool:
    return bool(request.headers.get("X-Searchbar", False))


def get_swatch_paginator(
    request: HttpRequest, items: QuerySet[Swatch], single_page: bool = False
) -> dict[str, Any]:
    """Paginate `items`; `single_page` puts everything on page one instead."""
    paginator_data = {}
    per_page = max(len(items), 1) if single_page else settings.PAGINATION_COUNT
    paginator = Paginator(items, per_page)
    paginator_data.update({"paginator": paginator})
    requested_page = None if single_page else request.GET.get("p", None)
    requested_page = get_paginator_page(requested_page, 1)
    is_infinite = is_infinite_scroll_request(request)

    if is_infinite:
        # don't render the rest of the page, just the cards
        paginator_data |= {"html": "partials/multiple_swatch_cards.partial"}

    if requested_page > 1 and not is_infinite:
        # When a page is requested specifically by the browser, include
        # previous pages. Normal routing will not need the previous pages
        # because they'll already be there.
        paginator_data |= {
            "previous_pages_to_render": [
                paginator.page(i) for i in range(1, requested_page)
            ]
        }
    try:
        page = paginator.page(requested_page)
    except EmptyPage:
        page = Swatch.objects.none()

    paginator_data.update({"swatches": page, "requested_page": requested_page})
    return paginator_data


def get_paginator_page(potential_page: Any, value_if_invalid: int) -> int:
    if not potential_page:
        return value_if_invalid
    else:
        try:
            return max(int(potential_page), 1)
        except ValueError:
            return value_if_invalid


def get_new_seed() -> int:
    # since we're screwing with the seed for the python `random` module,
    # we need a cryptographically secure way to generate a new seed.
    # This uses the underlying OS to generate a random number.
    return secrets.SystemRandom().getrandbits(64)


def filter_qs_by_search_string(
    qs: QuerySet, search_str: list[str] | str
) -> Optional[list[Q]]:
    if isinstance(search_str, str):
        search_str = search_str.strip().lower().split()
    for section in search_str:
        filters = (
            Q(color_name__icontains=section)
            | Q(manufacturer__name__icontains=section)
            | Q(filament_type__name__icontains=section)
        )

        if section in ["grey", "gray"]:
            filters = filters | Q(
                color_name__icontains="grey" if section == "gray" else "gray"
            )
        qs = qs.filter(filters)
    return qs


def is_sql_injection(link: str) -> bool:
    link = link.lower()

    # Substrings that, if present anywhere in the submission, flag it as an
    # injection attempt. These are deliberately specific (mostly function
    # calls, keyword pairs, or punctuation combos) so they don't trip on
    # ordinary English notes ("please update this link") or normal purchase
    # URLs. A bare "select" or "update" would be too aggressive; the paren'd
    # or paired forms below are what actually show up in payloads.
    injection_substrings = (
        # --- time-based blind injection ---
        "waitfor delay",
        "waitfor time",
        "pg_sleep",
        "dbms_pipe",
        "sleep(",
        "benchmark(",
        "sysdate()",
        # --- classic / subquery injection ---
        "(select",
        "select(",
        "from(",
        "union(",
        "union select",
        "union all select",
        "drop table",
        "truncate table",
        "insert into",
        "delete from",
        "load_file(",
        "into outfile",
        "into dumpfile",
        "information_schema",
        # --- boolean-based tautologies ---
        "1=1",
        "0=0",
        "'='",
        "' or '",
        "'or'",
        "having 1=1",
        # --- stacked queries ---
        "; drop",
        "; delete",
        "; insert",
        "; update",
        "; select",
        # --- command execution / dangerous functions ---
        "xp_cmdshell",
        "exec(",
        "execute(",
        "declare @",
        "extractvalue(",
        "updatexml(",
        "concat(",
        "convert(",
        "xor(",
        # --- string-literal breakouts ---
        # Adjacent or doubled quotes are how a payload closes/reopens a SQL
        # string (e.g. `1'"`, `' OR ''='`). Normal notes only ever contain a
        # lone apostrophe between characters (couldn't, Bob's, the 90's), so
        # these pairs don't trip on English prose or possessives.
        "'\"",
        "\"'",
        "''",
        '""',
        # --- comment markers / obfuscation ---
        "/*",
        "@@",
        "�",  # replacement char; shows up in mangled/encoded payloads
    )

    if any(needle in link for needle in injection_substrings):
        return True

    # Anchored patterns that are only meaningful at the very edges of the
    # submission (a lone "1" or a trailing SQL comment).
    return link == "1" or link.endswith("--")

# ---- Shared filtering helpers for views and API ----


def apply_color_family_filter(
    qs: QuerySet,
    cf: Optional[str],
    *,
    strict: bool = False,
) -> QuerySet:
    """Filter swatches by color family across `color_parent` or `alt_color_parent`.

    - Accepts slug or id via `Swatch().get_color_id_from_slug_or_id`.
    - When `strict=True`, raises Http404 if the slug/id is unknown (matching server views).
    - When `strict=False`, returns the original queryset if value is invalid (matching API).
    """
    if not cf or cf == "null":
        return qs
    try:
        f_id = Swatch().get_color_id_from_slug_or_id(cf)
    except UnknownSlugOrID:
        if strict:
            raise Http404
        return qs
    return qs.filter(Q(color_parent=f_id) | Q(alt_color_parent=f_id))


def apply_manufacturer_filter(
    qs: QuerySet,
    mfr: Optional[str],
    *,
    resolve: bool = True,
    strict: bool = False,
) -> QuerySet:
    """Filter by manufacturer.

    - When `resolve=True`, attempt to resolve slug from either id or slug via
      `Manufacturer().get_slug_from_id_or_slug`.
      - If resolution fails and `strict=True`, raise Http404 (server views behavior).
      - If resolution fails and `strict=False`, return the original queryset (API lenient behavior).
    - When `resolve=False`, filter directly by `manufacturer__slug=mfr` (API legacy behavior).
    """
    if not mfr or mfr == "null":
        return qs
    if not resolve:
        return qs.filter(manufacturer__slug=mfr)
    try:
        mfr_slug = Manufacturer().get_slug_from_id_or_slug(mfr)
    except Manufacturer.DoesNotExist:
        if strict:
            raise Http404
        return qs
    return qs.filter(manufacturer__slug=mfr_slug)


def apply_filament_parent_type_filter(qs: QuerySet, ft: Optional[str]) -> QuerySet:
    """Filter by filament parent type using either id or slug string."""
    if not ft or ft == "null":
        return qs
    try:
        int(ft)
        return qs.filter(filament_type__parent_type__id=ft)
    except ValueError:
        return qs.filter(filament_type__parent_type__slug=ft)


def parse_td_range(
    td: Optional[str], default: Tuple[float, float] = (0.0, 100.0)
) -> Tuple[float, float]:
    """Parse a transmission distance range string of the form "min-max" into floats.
    Falls back to `default` on error.
    """
    if not td or td == "null":
        return default
    try:
        min_td, max_td = [float(x) for x in td.split("-")]
        return min_td, max_td
    except Exception:
        return default


def apply_td_range_filter(
    qs: QuerySet,
    td: Optional[str],
    *,
    treat_full_as_no_filter: bool = True,
    default: Tuple[float, float] = (0.0, 100.0),
) -> QuerySet:
    """Apply `calculated_td` range filtering.

    - When `treat_full_as_no_filter=True`, a full-span range (<=0 and >=100) results in no filtering
      so swatches without TD remain visible (server views behavior).
    - When `treat_full_as_no_filter=False`, always filter using the parsed range (API behavior).
    """
    min_td, max_td = parse_td_range(td, default=default)
    if treat_full_as_no_filter and (min_td <= 0 and max_td >= 100):
        return qs
    return qs.filter(calculated_td__gte=min_td, calculated_td__lte=max_td)


def fire_and_forget(
    func: Callable[[Any], Any], *args: tuple, **kwargs: dict
) -> Callable[[Any], Any]:
    """Decorate functions to build a thread for a given function and trigger it.

    Originally from https://stackoverflow.com/a/59043636, this function
    prepares a thread for a given function and then starts it, intentionally
    severing communication with the thread so that we can continue moving
    on.

    This should be used sparingly and only when we are 100% sure that
    the function we are passing does not need to communicate with the main
    process and that it will exit cleanly (and that if it explodes, we don't
    care).
    """

    def wrapped(*args: tuple, **kwargs: dict) -> None:
        threading.Thread(target=func, args=args, kwargs=kwargs).start()

    return wrapped
