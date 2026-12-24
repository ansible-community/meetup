from __future__ import annotations

import logging
import os
import re
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, Literal, overload
from urllib.parse import urlencode, urljoin, urlparse

# External request types are supplied by the `types-requests` development dependency.
import requests  # type: ignore[reportMissingModuleSource]

if TYPE_CHECKING:
    from tools.common.cities import CityInfo

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("ansible_meetups")
logging.getLogger("urllib3").setLevel(logging.WARNING)


class ApiError(RuntimeError):
    """An API request failed or returned an unexpected response."""


def normalize_discourse_invite_url(value: Any) -> str | None:
    """Normalize a relative invite URL and reject links outside the Forum invite path."""
    if not isinstance(value, str) or not value.strip():
        return None
    forum_url = urlparse(DISCOURSE_URL)
    normalized_url = urljoin(f"{DISCOURSE_URL.rstrip('/')}/", value.strip())
    parsed_url = urlparse(normalized_url)
    if (
        parsed_url.scheme != forum_url.scheme
        or parsed_url.netloc.casefold() != forum_url.netloc.casefold()
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.query
        or parsed_url.fragment
        or not re.fullmatch(r"/invites/[A-Za-z0-9_-]+/?", parsed_url.path)
    ):
        return None
    return normalized_url


def run_cli(action: Callable[[], None]) -> None:
    """Run a CLI action and report a concise error for validation or API failures."""
    try:
        action()
    except ApiError as exc:
        logger.error("❌ Command failed: %s", exc)
        raise SystemExit(1) from exc


# --- Secrets (from environment) ---
PRETIX_URL = os.environ.get("PRETIX_URL", "https://rsvp.ansible.com")
PRETIX_API_TOKEN = os.environ.get("PRETIX_API_TOKEN")
DISCOURSE_API_KEY = os.environ.get("DISCOURSE_API_KEY")

# --- Ansible Community constants ---
DISCOURSE_URL = "https://forum.ansible.com"
DISCOURSE_API_USER = "system"
HTTP_USER_AGENT = (
    "Ansible-pretix-discourse-auth/0.1.0 (+https://github.com/ansible-community/meetup-pretix-discourse-auth)"
)
ORGANIZER_SLUG = "ansible-meetups"
ALL_ORGANISERS_GROUP = "meetup-all-organizers"
CONTACT_EMAIL = "ansible-community-events@redhat.com"
ANSIBLE_PRIMARY_COLOR = "#EE0000"
CODE_OF_CONDUCT_URL = "https://docs.ansible.com/ansible/devel/community/code_of_conduct.html"
PRIVACY_POLICY_URL = f"{DISCOURSE_URL}/privacy"
EVENTS_FORUM_URL = f"{DISCOURSE_URL}/c/events/8"

# --- Discourse IDs ---
DISCOURSE_PARENT_CATEGORY_ID = 8
GROUP_MEMBERS_PAGE_SIZE = 200

# --- Naming ---
EVENT_NAME_PREFIX = "Ansible Meetup"
ORGANISER_TEAM_PREFIX = "Ansible Meetup Organisers"
ORGANISERS_GROUP_PREFIX = "meetup-organisers"
INVITE_API_USERNAME = "gundalow"
INVITE_LIST_STATUSES = ("pending", "expired")
INVITE_EXPIRES_AT = "2035-05-01"
MEETUP_INVITE_DESCRIPTION_PREFIX = "Join Ansible "
WORLD_MAP_INVITE_DESCRIPTION_PREFIX = "World Map invite: "
MEETUP_PRO_INVITE_SOURCE = "Meetup Pro"
WORLD_MAP_INVITE_SOURCE = "World Map"
BADGE_MEETUP_SPEAKER = 123
BADGE_MEETUP_ORGANIZER = 124
BADGE_MEETUP_ATTENDEE = 127
BADGE_MEETUP_MIGRATED = 165
STAFF_TEAM_NAME = "Ansible Meetup Staff"
GROUP_VISIBILITY_OWNERS_ONLY = 4
GROUP_VISIBILITY_STAFF_ONLY = 3
MIGRATED_GROUP_NAME = "meetup-migrated-attendees"
WORLD_MAP_GROUP_NAME = "meetup-worldmap"
CITY_SLUG_RE = re.compile(r"^[a-z]+$")
ORGANIZERS_GROUP_RE = re.compile(r"^meetup-organisers-([a-z]+)$")
MONTH_SLUGS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
EVENT_SLUG_RE = re.compile(rf"^([a-z]+)-({'|'.join(MONTH_SLUGS)})-[0-9]{{4}}$")
API_REQUEST_TIMEOUT_SECONDS = 10
MAX_API_RETRIES = 3  # Retries after the initial request, shared by API clients.
DISCOURSE_MAX_REDIRECTS = 3
DISCOURSE_MAX_PAGES = 1_000
PRETIX_MAX_PAGES = 1_000
LUMA_API_BASE_URL = "https://public-api.luma.com"
LUMA_CALENDAR_URL = "https://luma.com/ansible-community"
LUMA_CALENDAR_NAME = "Ansible Community"
LUMA_CALENDAR_DESCRIPTION = "Ansible Community events"
LUMA_CALENDAR_AVATAR_URL = "https://images.lumacdn.com/uploads/hs/5de7e060-4fad-4529-9019-880dedf2c76c.png"
LUMA_CALENDAR_TINT_COLOR = "#5bbdbf"
LUMA_CALENDAR_WEBSITE = "https://forum.ansible.com/"
LUMA_CALENDAR_YOUTUBE_HANDLE = "AnsibleCommunity"
LUMA_CALENDAR_EVENT_DEFAULTS: dict[str, Any] = {
    "visibility": "private",
    "show_guest_list": False,
    "feedback_email": {"enabled": False},
}
LUMA_EVENT_THEME = "standard"
LUMA_EVENT_TINT_COLOR = LUMA_CALENDAR_TINT_COLOR
LUMA_DEFAULT_EVENT_COVER_URL = LUMA_CALENDAR_AVATAR_URL
LUMA_STANDARD_PAGE_THEME_VALUES = frozenset({"legacy", "standard"})
LUMA_PAGE_APPEARANCE_RE = re.compile(
    r'"theme_meta":\{"theme":"(?P<theme>[^"]+)"\}[\s\S]{0,512}?'
    r'"tint_color":"(?P<tint>#[0-9a-fA-F]{6})"'
)
LUMA_PAGE_REQUEST_TIMEOUT_SECONDS = 5
LUMA_API_REQUEST_TIMEOUT_SECONDS = 20
LUMA_MIN_REQUEST_INTERVAL_SECONDS = 0.35  # Below the documented 200 requests/minute calendar-key limit.
LUMA_HTTP_USER_AGENT = "Ansible-Luma-Community-Tools/1.0"
LUMA_PAGE_SIZE = 100
LUMA_MAX_PAGES = 1_000


def luma_event_page_appearance(url: str) -> dict[str, str] | None:
    """Read Luma's embedded event-page theme and tint values without authentication."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {"luma.com", "www.luma.com", "lu.ma"}:
        return None
    try:
        response = requests.get(
            url,
            headers={"User-Agent": LUMA_HTTP_USER_AGENT},
            timeout=LUMA_PAGE_REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        logger.warning("Luma event page appearance unavailable (%s)", type(exc).__name__)
        return None
    if response.status_code != 200:
        logger.warning("Luma event page appearance unavailable (HTTP %d)", response.status_code)
        return None
    match = LUMA_PAGE_APPEARANCE_RE.search(response.text)
    if match is None:
        logger.warning("Luma event page appearance fields were not found")
        return None
    return {"theme": match.group("theme"), "tint_color": match.group("tint")}


def luma_coordinate_is_valid(coordinate: Any) -> bool:
    """Return whether a Luma coordinate has valid numeric latitude and longitude."""
    if not isinstance(coordinate, dict):
        return False
    latitude = coordinate.get("latitude")
    longitude = coordinate.get("longitude")
    return (
        isinstance(latitude, (int, float))
        and not isinstance(latitude, bool)
        and -90 <= latitude <= 90
        and isinstance(longitude, (int, float))
        and not isinstance(longitude, bool)
        and -180 <= longitude <= 180
    )


# --- Pretix template ---
TEMPLATE_SLUG = "ansible-meetup-template-v6"
PRETIX_DISCOURSE_AUTH_PLUGIN = "pretix_discourse_auth"
PRETIX_CHECKOUT_SSO_SETTING = "pretix_discourse_auth_require_checkout_sso"
PRETIX_DIRECT_CHECKOUT_SETTING = "redirect_to_checkout_directly"
PRETIX_GENERATE_TICKETS_SETTING = "generate_tickets"
PRETIX_MEETUP_EVENT_SETTINGS: dict[str, Any] = {
    "max_items_per_order": 1,
    "invoice_address_asked": False,
    "attendee_names_asked": True,
    "attendee_names_required": True,
    PRETIX_DIRECT_CHECKOUT_SETTING: True,
    "attendee_emails_asked": False,
    "order_email_asked_twice": False,
    "ticket_download": True,
    "mail_attach_tickets": True,
    "mail_attach_ical": True,
    "payment_term_last": None,
}
DEFAULT_ITEM_NAME = "RSVP"
DEFAULT_ITEM_PRICE = "0.00"
PRETIX_DEFAULT_ITEM_SETTINGS: dict[str, Any] = {
    "name": {"en": DEFAULT_ITEM_NAME},
    "default_price": DEFAULT_ITEM_PRICE,
    "active": True,
    "admission": True,
    PRETIX_GENERATE_TICKETS_SETTING: True,
}
DEFAULT_QUOTA_NAME = "Capacity"
ORGANISER_PERMISSIONS: list[str] = [
    "event.orders:read",
    "event.orders:checkin",
]

# --- Security ---
RTBF_EMAIL_SUFFIX = "@anonymized.invalid"


class LumaApiClient:
    """Shared paced Luma client for event sync and read-only reports."""

    def __init__(self, api_key: str | None) -> None:
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": LUMA_HTTP_USER_AGENT})
        self.last_request_at = 0.0
        self.request_count = 0
        self.latest_rate_limit_headers: dict[str, str] = {}

    def request(
        self,
        method: str,
        endpoint: str,
        *,
        params: Any = None,
        payload: dict[str, Any] | None = None,
        authenticated: bool = True,
    ) -> requests.Response:
        """Make a paced Luma request, retrying only safe transient failures."""
        method_upper = method.upper()
        parsed = urlparse(endpoint)
        if parsed.scheme:
            url = endpoint
        else:
            path = endpoint if endpoint.startswith("/") else f"/{endpoint}"
            url = f"{LUMA_API_BASE_URL}{path}"
        parsed_url = urlparse(url)
        if (
            parsed_url.hostname != "public-api.luma.com"
            or parsed_url.scheme != "https"
            or parsed_url.username is not None
            or parsed_url.password is not None
            or parsed_url.port not in (None, 443)
        ):
            raise ApiError("Refusing to request a URL outside public-api.luma.com")

        if authenticated and not self.api_key:
            raise ApiError("LUMA_API_KEY is required for authenticated Luma requests")
        request_headers = {"x-luma-api-key": self.api_key} if authenticated and self.api_key else {}
        for attempt in range(MAX_API_RETRIES + 1):
            self._pace()
            self.request_count += 1
            try:
                response = self.session.request(
                    method_upper,
                    url,
                    params=params,
                    json=payload,
                    headers=request_headers,
                    timeout=LUMA_API_REQUEST_TIMEOUT_SECONDS,
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                if method_upper != "GET" or attempt == MAX_API_RETRIES:
                    raise ApiError(f"Luma {method_upper} request failed ({type(exc).__name__})") from None
                delay = min(2**attempt, 30)
                logger.warning(
                    "Transient Luma connection failure; retrying in %.1f seconds (%d/%d)",
                    delay,
                    attempt + 1,
                    MAX_API_RETRIES,
                )
                time.sleep(delay)
                continue
            finally:
                self.last_request_at = time.monotonic()

            self.latest_rate_limit_headers = {
                key: response.headers[key]
                for key in ("X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset")
                if key in response.headers
            }
            if response.status_code == 429 and method_upper == "GET" and attempt < MAX_API_RETRIES:
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = max(60.0, float(retry_after)) if retry_after is not None else 60.0
                except ValueError:
                    delay = 60.0
                logger.warning(
                    "Luma rate limit reached; retrying in %.1f seconds (%d/%d)",
                    delay,
                    attempt + 1,
                    MAX_API_RETRIES,
                )
                time.sleep(delay)
                continue
            if response.status_code >= 500 and method_upper == "GET" and attempt < MAX_API_RETRIES:
                delay = min(2**attempt, 30)
                logger.warning(
                    "Luma server error; retrying in %.1f seconds (%d/%d)",
                    delay,
                    attempt + 1,
                    MAX_API_RETRIES,
                )
                time.sleep(delay)
                continue
            return response
        raise ApiError(f"Luma {method_upper} exhausted retry attempts")

    def _pace(self) -> None:
        elapsed = time.monotonic() - self.last_request_at
        delay = LUMA_MIN_REQUEST_INTERVAL_SECONDS - elapsed
        if self.last_request_at and delay > 0:
            time.sleep(delay)


def nested_dicts(value: Any) -> list[dict[str, Any]]:
    """Return dictionaries nested in a JSON-like API value."""
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        found.append(value)
        for child in value.values():
            found.extend(nested_dicts(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(nested_dicts(child))
    return found


def luma_calendar_ids(response: dict[str, Any]) -> set[str]:
    """Find calendar API IDs in nested Luma entity responses."""
    return {
        value
        for item in nested_dicts(response)
        for key in ("calendar_api_id", "calendar_id", "api_id", "id")
        if isinstance((value := item.get(key)), str) and value.startswith("cal-")
    }


def iter_luma_pages(
    fetch_page: Callable[[Any], dict[str, Any]],
    base_params: dict[str, Any] | list[tuple[str, Any]],
    *,
    resource: str,
    page_limit: int = LUMA_MAX_PAGES,
) -> Iterator[dict[str, Any]]:
    """Yield cursor-paginated Luma responses with a shared loop and safety limit."""
    cursor: str | None = None
    seen_cursors: set[str] = set()
    for _ in range(page_limit):
        if isinstance(base_params, dict):
            request_params = {**base_params, "pagination_limit": LUMA_PAGE_SIZE}
            if cursor:
                request_params["pagination_cursor"] = cursor
        else:
            request_params = [*base_params, ("pagination_limit", LUMA_PAGE_SIZE)]
            if cursor:
                request_params.append(("pagination_cursor", cursor))
        response = fetch_page(request_params)
        yield response
        next_cursor = response.get("next_cursor")
        if isinstance(next_cursor, str) and next_cursor:
            if next_cursor in seen_cursors:
                raise ApiError(f"Luma {resource} pagination returned a repeated cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
            continue
        if response.get("has_more") is True:
            raise ApiError(f"Luma {resource} reports more pages but returned no cursor")
        return
    raise ApiError(f"Luma {resource} pagination exceeded the safety limit of {page_limit} pages")


class ApiClient:
    """Reusable Requests session with shared API URL, headers, and timeout."""

    def __init__(
        self,
        base_url: str,
        headers: dict[str, str | None],
        timeout: int,
        *,
        append_trailing_slash: bool = True,
        connection_retries: int = MAX_API_RETRIES,
    ) -> None:
        """Initialize a reusable API session.

        Args:
            base_url: Root URL used to resolve relative endpoint paths.
            headers: Default headers; entries with `None` values are omitted.
            timeout: Request timeout in seconds.
            append_trailing_slash: Whether to ensure relative endpoint paths end in `/`.
            connection_retries: Maximum retries for transient GET connection failures.
        """
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self.append_trailing_slash = append_trailing_slash
        self.connection_retries = connection_retries
        self.session = requests.Session()
        self.session.headers.update({key: value for key, value in headers.items() if value is not None})
        self.session.headers["User-Agent"] = HTTP_USER_AGENT

    def request(self, method: str, endpoint: str, **kwargs: Any) -> requests.Response:
        """Send a request with the client's URL, headers, and timeout defaults.

        Args:
            method: HTTP method to use.
            endpoint: Relative API path or absolute URL.
            **kwargs: Additional keyword arguments passed to Requests.

        Returns:
            The HTTP response.
        """
        if urlparse(endpoint).scheme:
            url = endpoint
        else:
            path, separator, query = endpoint.partition("?")
            path = path.rstrip("/")
            if self.append_trailing_slash and path:
                path += "/"
            url = urljoin(self.base_url, path.lstrip("/"))
            if separator:
                url = f"{url}?{query}"
        kwargs.setdefault("timeout", self.timeout)
        kwargs.setdefault("allow_redirects", False)
        for attempt in range(self.connection_retries + 1):
            try:
                return self.session.request(method, url, **kwargs)
            except (requests.ConnectionError, requests.Timeout):
                if method.upper() != "GET" or attempt == self.connection_retries:
                    raise
                delay = float(2**attempt)
                logger.warning(
                    "Transient API connection error for %s %s; retrying in %.1f seconds (%d/%d)",
                    method,
                    url,
                    delay,
                    attempt + 1,
                    self.connection_retries,
                )
                time.sleep(delay)
        raise RuntimeError("API request retry loop exited without a response")


PRETIX_CLIENT = ApiClient(
    f"{PRETIX_URL}/api/v1/organizers/{ORGANIZER_SLUG}/",
    {"Authorization": f"Token {PRETIX_API_TOKEN}" if PRETIX_API_TOKEN else None, "Content-Type": "application/json"},
    API_REQUEST_TIMEOUT_SECONDS,
    append_trailing_slash=True,
)
DISCOURSE_CLIENT = ApiClient(
    DISCOURSE_URL,
    {
        "Api-Key": DISCOURSE_API_KEY,
        "Api-Username": DISCOURSE_API_USER,
        "Content-Type": "application/json",
        "Accept": "application/json",
    },
    API_REQUEST_TIMEOUT_SECONDS,
    append_trailing_slash=False,
)
DISCOURSE_PUBLIC_CLIENT = ApiClient(
    DISCOURSE_URL,
    {"Accept": "application/json"},
    API_REQUEST_TIMEOUT_SECONDS,
    append_trailing_slash=False,
)


def discourse_opening_post_raw(response_text: str) -> str:
    """Extract opening-post Markdown from a Discourse ``/raw/{topic_id}`` response."""
    header_re = re.compile(r"(?m)^.*\|\s*#(?P<post_number>\d+)\s*$")
    separator_re = re.compile(r"(?m)^-{10,}\s*$")
    headers = list(header_re.finditer(response_text))
    opening_header = next((header for header in headers if header.group("post_number") == "1"), None)
    if not headers:
        return response_text.strip("\r\n")
    if opening_header is None:
        raise ApiError("Forum raw topic response did not contain opening post #1")

    body_start = opening_header.end()
    while body_start < len(response_text) and response_text[body_start] in "\r\n":
        body_start += 1
    next_header = next((header for header in headers if header.start() > opening_header.start()), None)
    body_end = next_header.start() if next_header else len(response_text)
    body = response_text[body_start:body_end]
    separator = separator_re.search(body)
    if separator and not body[separator.end() :].strip():
        body = body[: separator.start()]
    return body.rstrip("\r\n")


def get_city(name: str) -> CityInfo | None:
    """Look up a registered city slug case-insensitively."""
    name = name.lower()
    if not CITY_SLUG_RE.fullmatch(name):
        return None
    from tools.common.cities import CITIES

    for c in CITIES:
        if c.slug == name:
            return c
    return None


def __getattr__(name: str) -> Any:
    """Keep the former city-registry exports available to existing callers."""
    if name in {"ATTENDEE_GROUP_PREFIX", "CITIES", "CityInfo"}:
        from tools.common import cities

        return getattr(cities, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def discourse_user_in_group(username: str, group_name: str) -> bool:
    """Check whether a Discourse user is a member of a specific group."""
    resp = discourse_req("GET", f"u/{username}.json")
    if not resp or not isinstance(resp, dict):
        return False
    user_data = resp.get("user", {})
    groups = user_data.get("groups", [])
    return any(g.get("name") == group_name for g in groups)


def discourse_categories(*, root_id: int | None = None, include_response_body: bool = True) -> list[dict[str, Any]]:
    """Fetch all visible categories with complete nested subcategory data.

    Optionally filter the result to a root category and its descendants. Set
    `include_response_body=False` when callers must suppress remote error details.
    """
    categories_by_id: dict[int, dict[str, Any]] = {}
    child_ids_by_parent: dict[int, set[int]] = {}
    expected_child_ids: dict[int, set[int]] = {}
    parents_to_fetch: set[int] = set()

    def add_categories(rows: list[Any]) -> None:
        """Index categories and enqueue parents whose children are incomplete."""
        for row in rows:
            if not isinstance(row, dict):
                raise ApiError("Discourse categories response contains an invalid category")
            category_id = row.get("id")
            if not isinstance(category_id, int) or isinstance(category_id, bool) or category_id < 1:
                raise ApiError("Discourse categories response contains a category without a valid ID")
            categories_by_id.setdefault(category_id, row)
            parent_id = row.get("parent_category_id")
            if isinstance(parent_id, int) and not isinstance(parent_id, bool):
                child_ids_by_parent.setdefault(parent_id, set()).add(category_id)

            raw_expected = row.get("subcategory_ids")
            if raw_expected is not None:
                if not isinstance(raw_expected, list) or any(
                    not isinstance(child_id, int) or isinstance(child_id, bool) or child_id < 1
                    for child_id in raw_expected
                ):
                    raise ApiError(f"Discourse category {category_id} has invalid subcategory IDs")
                expected = set(raw_expected)
                expected_child_ids[category_id] = expected
                if not expected.issubset(child_ids_by_parent.get(category_id, set())):
                    parents_to_fetch.add(category_id)

            children = row.get("subcategory_list", row.get("subcategories", []))
            if children is not None:
                if not isinstance(children, list):
                    raise ApiError("Discourse categories response contains invalid subcategories")
                add_categories(children)

    def category_rows(response: Mapping[str, Any]) -> list[Any]:
        """Extract a validated page of categories from a Discourse response."""
        category_list = response.get("category_list")
        if not isinstance(category_list, dict):
            raise ApiError("Discourse categories response is missing category_list")
        rows = category_list.get("categories")
        if not isinstance(rows, list):
            raise ApiError("Discourse categories response is missing categories")
        return rows

    def fetch_pages(*, parent_category_id: int | None = None) -> None:
        """Read a category listing until its terminal empty page."""
        page = 1
        page_ids_seen: set[int] = set()
        for _ in range(DISCOURSE_MAX_PAGES):
            params: dict[str, str | int] = {"include_subcategories": "true"}
            if page > 1:
                params["page"] = page
            if parent_category_id is not None:
                params["parent_category_id"] = parent_category_id
            response = discourse_req(
                "GET",
                f"categories.json?{urlencode(params)}",
                include_response_body=include_response_body,
            )
            rows = category_rows(response)
            if not rows:
                return
            for row in rows:
                if not isinstance(row, dict):
                    raise ApiError("Discourse categories response contains an invalid category")
                category_id = row.get("id")
                if not isinstance(category_id, int) or isinstance(category_id, bool) or category_id < 1:
                    raise ApiError("Discourse categories response contains a category without a valid ID")
                if category_id in page_ids_seen:
                    raise ApiError("Discourse category pages overlapped; rerun provisioning")
                page_ids_seen.add(category_id)
            add_categories(rows)
            page += 1
        raise ApiError(f"Discourse category listing exceeded the safety limit of {DISCOURSE_MAX_PAGES} pages")

    fetch_pages()
    while parents_to_fetch:
        parent_id = parents_to_fetch.pop()
        if parent_id not in expected_child_ids:
            continue
        if expected_child_ids[parent_id].issubset(child_ids_by_parent.get(parent_id, set())):
            continue
        fetch_pages(parent_category_id=parent_id)
        if not expected_child_ids[parent_id].issubset(child_ids_by_parent.get(parent_id, set())):
            raise ApiError(f"Discourse category {parent_id} returned an incomplete subcategory list")

    categories = list(categories_by_id.values())
    if root_id is not None:
        by_id = {category.get("id"): category for category in categories if isinstance(category.get("id"), int)}
        if root_id not in by_id:
            raise ApiError(f"Discourse category {root_id} was not returned by categories.json")
        children_by_parent: dict[int, set[int]] = {}
        for category in categories:
            category_id = category.get("id")
            parent_id = category.get("parent_category_id")
            if isinstance(category_id, int) and isinstance(parent_id, int):
                children_by_parent.setdefault(parent_id, set()).add(category_id)

        included_ids = {root_id}
        pending_ids = [root_id]
        while pending_ids:
            for category_id in children_by_parent.get(pending_ids.pop(), set()):
                if category_id not in included_ids:
                    included_ids.add(category_id)
                    pending_ids.append(category_id)
        categories = [category for category in categories if category.get("id") in included_ids]
    return categories


def pre_flight_checks(*, require_discourse: bool = True, require_pretix: bool = True) -> None:
    """Validate configured API credentials and probe required Pretix read access.

    Args:
        require_discourse: When False, skip the DISCOURSE_API_KEY check
            (for scripts that only use Pretix).
        require_pretix: When False, skip Pretix token, URL, and API checks
            (for scripts that only use Discourse).
    """
    missing = []
    if require_pretix and not PRETIX_API_TOKEN:
        missing.append("PRETIX_API_TOKEN")
    if require_discourse and not DISCOURSE_API_KEY:
        missing.append("DISCOURSE_API_KEY")
    if require_pretix:
        parsed = urlparse(PRETIX_URL)
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            logger.error("❌ PRETIX_URL must use HTTPS outside localhost/loopback")
            missing.append("secure PRETIX_URL")
    if missing:
        logger.error("❌ Missing required environment variables: %s", ", ".join(missing))
        sys.exit(1)
    if require_pretix:
        logger.info("preflight status=checking service=pretix permission=event_inventory_read target=%s", PRETIX_URL)
        try:
            response = pretix_req("GET", "events")
        except ApiError as exc:
            raise ApiError(
                f"Pre-flight failed: Pretix event inventory read at {PRETIX_URL} was rejected. "
                f"Check that PRETIX_API_TOKEN is valid for this Pretix instance and can list organizer events. "
                f"Details: {exc}"
            ) from exc
        if not isinstance(response.get("results"), list):
            raise ApiError(f"Pre-flight failed: Pretix event inventory at {PRETIX_URL} did not return a results list")
        logger.info("preflight status=pass service=pretix permission=event_inventory_read target=%s", PRETIX_URL)


def pretix_req(method: str, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Make an authenticated Pretix API request.

    Returns parsed JSON on success. Raises ApiError on every failure.
    """
    try:
        resp = _pretix_request(method, endpoint, json=payload)
    except requests.RequestException as exc:
        raise ApiError(f"Pretix {method} {endpoint} connection error: {exc}") from exc
    if resp.status_code not in (200, 201, 204):
        raise ApiError(f"Pretix {method} {endpoint} failed: {resp.status_code} {resp.text[:200]}")
    if not resp.text:
        if method.upper() in {"GET", "POST"}:
            raise ApiError(f"Pretix {method} {endpoint} returned an empty response body")
        return {}
    try:
        data = resp.json()
    except ValueError as exc:
        raise ApiError(f"Pretix {method} {endpoint} returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise ApiError(f"Pretix {method} {endpoint} returned non-object JSON")
    return data


def _pretix_request(method: str, endpoint: str, **kwargs: Any) -> requests.Response:
    """Retry safe Pretix GETs after rate limits and temporary server failures."""
    method_upper = method.upper()
    for attempt in range(MAX_API_RETRIES + 1):
        response = PRETIX_CLIENT.request(method_upper, endpoint, **kwargs)
        retryable = response.status_code == 429 or response.status_code >= 500
        if method_upper != "GET" or not retryable or attempt == MAX_API_RETRIES:
            return response
        retry_after = response.headers.get("Retry-After")
        try:
            delay = min(60.0, max(0.0, float(retry_after))) if retry_after is not None else float(2**attempt)
        except ValueError:
            delay = float(2**attempt)
        logger.warning(
            "Pretix %s %s returned HTTP %d; retrying in %.1f seconds (%d/%d)",
            method_upper,
            endpoint,
            response.status_code,
            delay,
            attempt + 1,
            MAX_API_RETRIES,
        )
        time.sleep(delay)
    raise RuntimeError("Pretix request retry loop exited without a response")


def safe_discourse_url(value: str, *, base_url: str | None = None) -> str:
    """Resolve a URL and require it to remain on the configured HTTPS Forum origin."""
    configured = urlparse(DISCOURSE_URL)
    reference_url = base_url or f"{DISCOURSE_URL.rstrip('/')}/"
    if not urlparse(reference_url).scheme:
        reference_url = urljoin(f"{DISCOURSE_URL.rstrip('/')}/", reference_url)
    target = urlparse(urljoin(reference_url, value))
    try:
        configured_port = configured.port or (443 if configured.scheme == "https" else 80)
        target_port = target.port or (443 if target.scheme == "https" else 80)
    except ValueError as exc:
        raise ApiError("Discourse redirect returned an invalid URL") from exc
    if (
        configured.scheme != "https"
        or target.scheme != "https"
        or target.hostname != configured.hostname
        or target_port != configured_port
        or target.username is not None
        or target.password is not None
    ):
        raise ApiError("Discourse URL is outside the configured Forum origin")
    return target.geturl()


@overload
def discourse_req(
    method: str,
    endpoint: str,
    payload: dict[str, Any] | None = None,
    *,
    run_as: str | None = None,
    include_response_body: bool = True,
    response_format: Literal["json"] = "json",
) -> dict[str, Any]: ...


@overload
def discourse_req(
    method: str,
    endpoint: str,
    payload: dict[str, Any] | None = None,
    *,
    run_as: str | None = None,
    include_response_body: bool = True,
    response_format: Literal["text"],
) -> str: ...


def discourse_req(
    method: str,
    endpoint: str,
    payload: dict[str, Any] | None = None,
    *,
    run_as: str | None = None,
    include_response_body: bool = True,
    response_format: Literal["json", "text"] = "json",
) -> dict[str, Any] | str:
    """Make an authenticated Discourse API request.

    Args:
        run_as: Override the API username for this request (e.g. to post
            on behalf of a specific user).
        include_response_body: Include a truncated response body in HTTP errors.
        response_format: Return parsed JSON or the response text.

    GET requests follow up to `DISCOURSE_MAX_REDIRECTS` same-origin redirects.
    Other methods do not follow redirects, so ambiguous writes are never repeated.

    Returns parsed JSON on success. Raises ApiError on every failure.
    """
    resp: requests.Response | None = None
    for attempt in range(MAX_API_RETRIES + 1):
        try:
            headers = {"Api-Username": run_as} if run_as else None
            request_endpoint = endpoint
            for redirect_count in range(DISCOURSE_MAX_REDIRECTS + 1):
                resp = DISCOURSE_CLIENT.request(method, request_endpoint, json=payload, headers=headers)
                if method.upper() != "GET" or resp.status_code not in {301, 302, 303, 307, 308}:
                    break
                location = resp.headers.get("Location")
                if not location:
                    break
                if redirect_count == DISCOURSE_MAX_REDIRECTS:
                    raise ApiError(f"Discourse GET {endpoint} exceeded the safe redirect limit")
                request_endpoint = safe_discourse_url(location, base_url=request_endpoint)
        except requests.RequestException as exc:
            message = f"Discourse {method} {endpoint} connection error"
            if include_response_body:
                message += f": {exc}"
                raise ApiError(message) from exc
            raise ApiError(message) from None
        if resp is None:
            raise ApiError(f"Discourse {method} {endpoint} did not make a request")
        if resp.status_code != 429:
            break
        if attempt == MAX_API_RETRIES:
            message = f"Discourse {method} {endpoint} failed after rate-limit retries: 429"
            if include_response_body:
                message += f" {resp.text[:200]}"
            else:
                logger.error("Discourse request failed: method=%s endpoint=%s status=429", method, endpoint)
            raise ApiError(message)

        retry_after = resp.headers.get("Retry-After")
        try:
            delay = float(retry_after) if retry_after is not None else None
        except ValueError:
            delay = None
        if delay is None:
            try:
                error_body = resp.json()
            except ValueError:
                error_body = {}
            extras = error_body.get("extras") if isinstance(error_body, dict) else None
            wait_seconds = extras.get("wait_seconds") if isinstance(extras, dict) else None
            delay = (
                float(wait_seconds)
                if isinstance(wait_seconds, (int, float)) and not isinstance(wait_seconds, bool) and wait_seconds >= 0
                else float(2**attempt)
            )

        logger.warning(
            "Discourse rate limit for %s %s; retrying in %.1f seconds (%d/%d)",
            method,
            endpoint,
            delay,
            attempt + 1,
            MAX_API_RETRIES,
        )
        time.sleep(delay)

    if resp is None:
        raise ApiError(f"Discourse {method} {endpoint} did not make a request")
    if resp.status_code not in (200, 201, 204):
        message = f"Discourse {method} {endpoint} failed: {resp.status_code}"
        if include_response_body:
            message += f" {resp.text[:200]}"
        else:
            logger.error(
                "Discourse request failed: method=%s endpoint=%s status=%d", method, endpoint, resp.status_code
            )
        raise ApiError(message)
    if not resp.text:
        if method.upper() in {"GET", "POST"}:
            raise ApiError(f"Discourse {method} {endpoint} returned an empty response body")
        return {}
    if response_format == "text":
        return resp.text
    try:
        data = resp.json()
    except ValueError as exc:
        raise ApiError(f"Discourse {method} {endpoint} returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise ApiError(f"Discourse {method} {endpoint} returned non-object JSON")
    return data


def discourse_topic_is_public(topic_id: int) -> bool:
    """Check whether an unauthenticated visitor can read a Forum topic.

    A normal Discourse API request uses the configured API key and therefore
    cannot establish public visibility. This probe deliberately uses a
    separate client without API credentials. A missing or restricted topic is
    not public; other failures are errors so callers can fail closed.
    """
    if not isinstance(topic_id, int) or isinstance(topic_id, bool) or topic_id < 1:
        raise ApiError("Forum topic public-read check requires a positive topic ID")

    endpoint = f"/t/{topic_id}.json"
    for attempt in range(MAX_API_RETRIES + 1):
        request_endpoint = endpoint
        response: requests.Response | None = None
        try:
            for redirect_count in range(DISCOURSE_MAX_REDIRECTS + 1):
                response = DISCOURSE_PUBLIC_CLIENT.request("GET", request_endpoint)
                if response.status_code not in {301, 302, 303, 307, 308}:
                    break
                location = response.headers.get("Location")
                if not location:
                    break
                if redirect_count == DISCOURSE_MAX_REDIRECTS:
                    raise ApiError(f"Anonymous Forum GET {endpoint} exceeded the safe redirect limit")
                request_endpoint = safe_discourse_url(location, base_url=request_endpoint)
                if urlparse(request_endpoint).path.rstrip("/") == "/login":
                    return False
        except requests.RequestException as exc:
            raise ApiError(f"Anonymous Forum GET {endpoint} connection error") from exc

        if response is None:
            raise ApiError(f"Anonymous Forum GET {endpoint} did not make a request")
        if response.status_code in {401, 403, 404}:
            return False
        if response.status_code == 429:
            if attempt == MAX_API_RETRIES:
                raise ApiError(f"Anonymous Forum GET {endpoint} failed after rate-limit retries: 429")
            retry_after = response.headers.get("Retry-After")
            try:
                delay = float(retry_after) if retry_after is not None else float(2**attempt)
            except ValueError:
                delay = float(2**attempt)
            logger.warning(
                "Discourse public-read rate limit for %s; retrying in %.1f seconds (%d/%d)",
                endpoint,
                delay,
                attempt + 1,
                MAX_API_RETRIES,
            )
            time.sleep(max(0.0, delay))
            continue
        if response.status_code != 200:
            raise ApiError(f"Anonymous Forum GET {endpoint} failed: HTTP {response.status_code}")
        try:
            topic = response.json()
        except ValueError as exc:
            raise ApiError(f"Anonymous Forum GET {endpoint} returned invalid JSON") from exc
        returned_topic_id = topic.get("id") if isinstance(topic, dict) else None
        if (
            not isinstance(returned_topic_id, int)
            or isinstance(returned_topic_id, bool)
            or returned_topic_id != topic_id
        ):
            raise ApiError(f"Anonymous Forum GET {endpoint} returned an unexpected topic")
        return True

    raise ApiError(f"Anonymous Forum GET {endpoint} exhausted rate-limit retries")


def pretix_list_all(endpoint: str) -> list[dict[str, Any]]:
    """Fetch all results from a paginated Pretix list endpoint."""
    results: list[dict[str, Any]] = []
    seen_record_ids: set[tuple[str, str]] = set()
    resp = pretix_req("GET", endpoint)
    expected_count: int | None = None
    configured_url = urlparse(PRETIX_URL)
    api_base = urljoin(
        f"{PRETIX_URL.rstrip('/')}/",
        f"api/v1/organizers/{ORGANIZER_SLUG}/",
    )
    expected_path_prefix = f"{configured_url.path.rstrip('/')}/api/v1/organizers/{ORGANIZER_SLUG}/"

    def checked_next_url(next_url: str) -> str:
        """Validate pagination URLs and upgrade same-host HTTP links behind TLS proxies."""
        resolved = urlparse(urljoin(api_base, next_url))
        try:
            explicit_port = resolved.port
        except ValueError as exc:
            raise ApiError("Pretix pagination returned an invalid URL") from exc
        if (
            configured_url.scheme == "https"
            and resolved.scheme == "http"
            and resolved.hostname == configured_url.hostname
            and explicit_port in (None, 80)
            and resolved.username is None
            and resolved.password is None
        ):
            # Pretix may build an absolute HTTP next URL when TLS terminates at a
            # reverse proxy. Keep the API token on the configured HTTPS origin.
            resolved = resolved._replace(scheme="https", netloc=configured_url.netloc)
        try:
            configured_port = configured_url.port or (443 if configured_url.scheme == "https" else 80)
            resolved_port = resolved.port or (443 if resolved.scheme == "https" else 80)
        except ValueError as exc:
            raise ApiError("Pretix pagination returned an invalid URL") from exc
        if (
            resolved.scheme != configured_url.scheme
            or resolved.hostname != configured_url.hostname
            or resolved_port != configured_port
            or resolved.username is not None
            or resolved.password is not None
            or not resolved.path.startswith(expected_path_prefix)
        ):
            raise ApiError(
                "Pretix pagination URL is outside the configured organizer API "
                f"(scheme={resolved.scheme!r}, host={resolved.hostname!r}, path={resolved.path!r})"
            )
        return resolved.geturl()

    seen_next_urls: set[str] = set()
    page_count = 1
    while True:
        batch = resp.get("results")
        if not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch):
            raise ApiError("Pretix list response contains invalid results")
        for item in batch:
            record_id = item.get("id")
            if record_id is None:
                continue
            if isinstance(record_id, bool) or not isinstance(record_id, (int, str)):
                raise ApiError("Pretix list response contains an invalid record ID")
            identity = (type(record_id).__name__, str(record_id))
            if identity in seen_record_ids:
                raise ApiError("Pretix pagination returned a duplicate record; rerun the operation")
            seen_record_ids.add(identity)
        results.extend(batch)
        reported_count = resp.get("count")
        if reported_count is not None:
            if not isinstance(reported_count, int) or isinstance(reported_count, bool) or reported_count < 0:
                raise ApiError("Pretix list response contains an invalid count")
            if expected_count is not None and reported_count != expected_count:
                raise ApiError("Pretix list count changed during pagination; rerun the operation")
            expected_count = reported_count
        next_url = resp.get("next")
        if next_url is None:
            break
        if not isinstance(next_url, str) or not next_url:
            raise ApiError("Pretix pagination returned an invalid next URL")
        page_url = checked_next_url(next_url)
        if page_url in seen_next_urls:
            raise ApiError("Pretix pagination returned a repeated next URL")
        if page_count >= PRETIX_MAX_PAGES:
            raise ApiError(f"Pretix pagination exceeded the safety limit of {PRETIX_MAX_PAGES} pages")
        seen_next_urls.add(page_url)
        try:
            page_resp = _pretix_request("GET", page_url)
            if page_resp.status_code != 200:
                raise ApiError(f"Pretix pagination failed: {page_resp.status_code}")
            resp = page_resp.json()
            if not isinstance(resp, dict):
                raise ApiError("Pretix pagination returned non-object JSON")
            page_count += 1
        except (requests.RequestException, ValueError) as exc:
            raise ApiError("Pretix pagination request failed") from exc
    if expected_count is not None and len(results) != expected_count:
        raise ApiError(f"Pretix pagination returned {len(results)} of {expected_count} records")
    return results


def check_event_exists(slug: str) -> bool:
    """Check for a slug in the events visible to the configured API token.

    Pretix returns 403 for a detail lookup when an event is missing as well as
    when the token cannot view it. The organizer event list is the safe
    read-only inventory for this check; it only establishes visibility to this
    token, not global non-existence.
    """
    try:
        events = pretix_list_all("events")
    except ApiError as exc:
        raise ApiError(
            f"Cannot check Pretix event {slug!r}: GET events/ failed, so its existence "
            f"cannot be established for this API token. Confirm the token can list "
            f"organizer events and check its team permissions. Details: {exc}"
        ) from exc
    return any(event.get("slug") == slug for event in events)
