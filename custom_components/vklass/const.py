"""Constants for the Vklass integration."""

from datetime import time, timedelta
from typing import Final

DOMAIN: Final = "vklass"

LOGIN_PAGE: Final = "https://auth.vklass.se/credentials"
LOGIN_SIGNIN: Final = f"{LOGIN_PAGE}/signin"
BASE_URL: Final = "https://custodian.vklass.se"
HOME_URL: Final = f"{BASE_URL}/Home/Welcome"
NEWS_URL: Final = f"{BASE_URL}/Home/News/"
# Lists every child with student id and full name, also on holidays. Only ids and names are read from it.
ACCOUNT_SETTINGS_URL: Final = f"{BASE_URL}/Account/Settings/"
CALENDAR_URL: Final = f"{BASE_URL}/Events/FullCalendar"
CARE_URL: Final = f"{BASE_URL}/CareSchedule/Overview/"
SCOREBOARD_URL: Final = f"{BASE_URL}/Account/Scoreboard"
ABSENCE_URL: Final = f"{BASE_URL}/Absence/Notify/"

# Full refresh. Vklass is called only this often, plus the presence refresh below.
# Full refresh at these local hours (and once at start-up)
FULL_REFRESH_HOURS: Final = (7, 17)
# A Repairs issue is shown when the care schedule has been unreadable this long
CARE_ISSUE_AFTER: Final = timedelta(days=2)
# Grades and courses are fetched at the first full refresh on this weekday (4 = Friday)
SCHOOL_DATA_WEEKDAY: Final = 4
# A child missing from this many full refreshes in a row has its device removed
STALE_DEVICE_REFRESHES: Final = 2
# A rejected sign-in this soon after a successful one with the same username counts as a temporary
# block, not as a wrong password (Vklass answers quick repeated sign-ins the same way)
LOGIN_BLOCK_WINDOW: Final = timedelta(minutes=15)
# Sign-in pacing for background sign-ins (not the setup and reauth forms, which the user starts):
# at least this long between two attempts with the same username
LOGIN_MIN_GAP: Final = timedelta(minutes=2)
# after a refused sign-in, wait this long, doubling for each refusal in a row, up to LOGIN_BACKOFF_MAX
LOGIN_BACKOFF_START: Final = timedelta(minutes=15)
LOGIN_BACKOFF_MAX: Final = timedelta(hours=2)
# Names of children seen before, by student id. Lets a welcome card without an id be matched by name
DATA_KNOWN_CHILDREN: Final = "known_children"
# Discovered school ids, kept in the config entry data so they are not looked up at every start
DATA_SCHOOL_IDS: Final = "discovered_school_ids"
# When the care schedule started failing, kept over restarts so the Repairs issue can still appear
DATA_CARE_FAILING_SINCE: Final = "care_failing_since"
# Presence (attendance and care times) during school start, on weekdays only
PRESENCE_INTERVAL: Final = timedelta(minutes=15)
PRESENCE_START: Final = time(7, 0)
PRESENCE_END: Final = time(8, 30)
# Check-in in the afternoon, the same refresh
PRESENCE_AFTERNOON_START: Final = time(15, 30)
PRESENCE_AFTERNOON_END: Final = time(17, 0)
# Recompute time-dependent values from stored data. No network calls.
RECOMPUTE_INTERVAL: Final = timedelta(hours=1)
CALENDAR_DAYS: Final = 7
# Assignments (homework, tests) are listed this many days ahead. Vklass answers at most about
# four weeks per calendar request, so the window is fetched one CALENDAR_DAYS chunk at a time.
ASSIGNMENT_DAYS: Final = 14
# TEMPORARY (live test only): also fetch and show assignments this many days back
ASSIGNMENT_TEST_LOOKBACK_DAYS: Final = 21
# At most this many assignment pages are fetched per full refresh, for files and assessment type
ASSIGNMENT_DETAILS_MAX: Final = 20
# Descriptions longer than this are cut in the sensor attributes
ASSIGNMENT_TEXT_MAX: Final = 2000
# Fired once per new assignment seen after start-up
EVENT_NEW_ASSIGNMENT: Final = "vklass_new_assignment"
REQUEST_TIMEOUT: Final = 20
# Largest news attachment that is downloaded
MAX_DOWNLOAD_BYTES: Final = 25_000_000
IDROTT_CODE: Final = "idh"
LESSON_EVENT_TYPE: Final = 1
NEWS_DAYS: Final = 3
# How far back vklass.list_news and vklass.resend_news_article look for older articles
NEWS_LOOKBACK_DAYS: Final = 60

# News articles: event vklass_new_article and attachment downloads (options)
OPTION_DOWNLOAD_ATTACHMENTS: Final = "download_attachments"
OPTION_ATTACHMENT_RETENTION_DAYS: Final = "attachment_retention_days"
OPTION_NEWS_EVENT_TEXT_LENGTH: Final = "news_event_text_length"
OPTION_NEWS_LOOKBACK_DAYS: Final = "news_lookback_days"
DEFAULT_ATTACHMENT_RETENTION_DAYS: Final = 30
DEFAULT_NEWS_EVENT_TEXT_LENGTH: Final = 2000
DEFAULT_NEWS_LOOKBACK_DAYS: Final = NEWS_DAYS
MAX_ATTACHMENT_RETENTION_DAYS: Final = 365
MAX_NEWS_EVENT_TEXT_LENGTH: Final = 20000

# Options key: {"<student id>": <elementary school id>}
OPTION_SCHOOL_IDS: Final = "school_ids"

# Calendar categories, derived from the CSS class Vklass puts on each event.
CATEGORY_BY_CLASS = {
    "vk-cl-event-lecture": "lecture",
    "vk-cl-event-assignment": "assignment",
    "vk-cl-event-event": "event",
    "vk-cl-event-plan": "plan",
    "vk-cl-event-vacantday": "vacantday",
}
CATEGORY_BY_EVENT_TYPE = {
    1: "lecture",
    2: "assignment",
    4: "event",
    8: "vacantday",
    16: "plan",
}
CALENDAR_CATEGORIES: Final = (
    "lecture",
    "event",
    "assignment",
    "plan",
    "vacantday",
    "other",
)

# Event type 4 (calendar event) is treated as a lesson, but never as idrott.
LESSON_CATEGORIES: Final = ("lecture", "event")
IDROTT_CATEGORY: Final = "lecture"
SESSION_SEPARATOR: Final = " | "

OPTION_CALENDAR_CATEGORIES: Final = "calendar_categories"

# Config entry data keys. Same strings as Home Assistant's CONF_USERNAME and CONF_PASSWORD.
DATA_USERNAME: Final = "username"
DATA_PASSWORD: Final = "password"
DATA_COOKIE: Final = "cookie"
CONF_AUTH_METHOD: Final = "auth_method"

AUTH_PASSWORD: Final = "password"
AUTH_COOKIE: Final = "cookie"

# The Vklass session cookie. It is set on the parent domain so every Vklass host receives it.
COOKIE_NAME: Final = "se.vklass.authentication"
COOKIE_DOMAIN: Final = ".vklass.se"

# Light refresh: unread messages, notifications and news every hour.
# It also keeps the session alive (a session has been seen to last over 8 hours idle).
KEEPALIVE_INTERVAL: Final = timedelta(hours=1)
# Password logins skip the light refresh between these hours (local time). Cookie logins never skip.
KEEPALIVE_QUIET_START_HOUR: Final = 22
KEEPALIVE_QUIET_END_HOUR: Final = 6
# On Saturdays and Sundays the light refresh runs once, at the first tick from this hour.
# The full refreshes at 07 and 17 also fetch messages and news.
WEEKEND_LIGHT_REFRESH_HOUR: Final = 12

# Hide all-day events that span several days (for example a term or a plan) from the calendar.
OPTION_HIDE_MULTIDAY_ALLDAY: Final = "hide_multiday_all_day"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)

# Recalculate this long after a lesson starts (lets arrivals show up before the sensor updates)
LESSON_START_RECALC_DELAY: Final = timedelta(minutes=10)
