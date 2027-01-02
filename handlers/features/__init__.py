"""Feature panels. Each module is a BotRouter mixin with its own `_cb_<kind>` callback handler
and, where it asks for text, an `_input_<kind>` handler (see handlers/routing.py)."""

from __future__ import annotations

from handlers.features.auto_backup import AutoBackupMixin
from handlers.features.auto_tasks import AutoTasksMixin
from handlers.features.backup import BackupMixin
from handlers.features.categories import CategoriesMixin
from handlers.features.category_rules import CategoryRulesMixin
from handlers.features.digest import DigestMixin
from handlers.features.filemanager import FileManagerMixin
from handlers.features.flows import FlowsMixin
from handlers.features.health_monitor import HealthMonitorMixin
from handlers.features.heartbeat import HeartbeatMixin
from handlers.features.hold import HoldMixin
from handlers.features.indexer import IndexerMixin
from handlers.features.me import MeMixin
from handlers.features.media_server import MediaServerMixin
from handlers.features.oom import OomMixin
from handlers.features.opkg import OpkgMixin
from handlers.features.peers import PeersMixin
from handlers.features.pins import PinsMixin
from handlers.features.profiles import ProfilesMixin
from handlers.features.push_panel import PushPanelMixin
from handlers.features.qbt_profile import QbtProfileMixin
from handlers.features.quiet_hours import QuietHoursMixin
from handlers.features.requests import RequestsMixin
from handlers.features.rss import RssMixin
from handlers.features.search import SearchMixin
from handlers.features.send_files import SendFilesMixin
from handlers.features.services import ServicesMixin
from handlers.features.setup_wizard import SetupWizardMixin
from handlers.features.smart import SmartMixin
from handlers.features.smart_rules import SmartRulesMixin
from handlers.features.speed_schedule import SpeedScheduleMixin
from handlers.features.startup import StartupNoticesMixin
from handlers.features.timezone import TimezoneMixin
from handlers.features.torrent_manage import TorrentManageMixin
from handlers.features.users import UsersMixin
from handlers.features.watchlist import WatchlistMixin

FEATURE_MIXINS = (
    PushPanelMixin,
    MeMixin,
    IndexerMixin,
    RequestsMixin,
    TorrentManageMixin,
    RssMixin,
    ServicesMixin,
    OpkgMixin,
    SmartMixin,
    OomMixin,
    DigestMixin,
    SpeedScheduleMixin,
    HealthMonitorMixin,
    UsersMixin,
    SearchMixin,
    CategoriesMixin,
    PeersMixin,
    BackupMixin,
    QuietHoursMixin,
    FlowsMixin,
    HoldMixin,
    SmartRulesMixin,
    AutoTasksMixin,
    ProfilesMixin,
    PinsMixin,
    HeartbeatMixin,
    AutoBackupMixin,
    CategoryRulesMixin,
    StartupNoticesMixin,
    TimezoneMixin,
    WatchlistMixin,
    MediaServerMixin,
    QbtProfileMixin,
    SendFilesMixin,
    FileManagerMixin,
    SetupWizardMixin,
)

# kind -> (minimum number of parts, takes text input)
FEATURE_ROUTES = {
    "nt": (2, True),
    "me": (2, False),
    "ix": (2, True),
    "rq": (2, False),
    "tm": (2, True),
    "rs": (2, True),
    "sv": (2, False),
    "op": (2, False),
    "sm": (2, False),
    "om": (2, True),
    "dg": (2, True),
    "ss": (2, True),
    "ms": (2, True),
    "us": (2, True),
    "sr": (2, True),
    "ct": (2, True),
    "pr": (5, True),
    "bk": (2, True),
    "qh": (2, True),
    "hd": (2, False),
    "fw": (2, False),
    "rl": (2, True),
    "at": (2, True),
    "pf": (2, True),
    "mp": (2, False),
    "hk": (2, True),
    "ab": (2, True),
    "cg": (2, True),
    "qs": (2, False),
    "tz": (2, True),
    "wl": (2, True),
    "md": (2, True),
    "qp": (2, False),
    "sf": (3, False),
    "fm": (2, True),
    "su": (1, True),
}

# Feature panels that operators may use as well (torrent control); every other feature is admin-only.
OPERATOR_FEATURES = frozenset({"tm", "pr", "sr", "sf"})
# Open to everyone the bot knows (the handler checks per action): the person's own /me page.
PUBLIC_FEATURES = frozenset({"me"})
