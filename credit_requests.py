from calendar import monthrange
from collections.abc import Iterable, Mapping, Set
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
from itertools import combinations, groupby, tee
import json
import re
import sqlite3
from unicodedata import normalize

from credit_items import (
    CREDIT_ITEMS_BY_KEY, MENTOR_MONTHLY, MENTORED_FRONTIER_PAPER, MENTORED_PAPER, RECRUITMENT_INTERVIEW, RESOURCES,
)


MAX_BATCH_ITEMS = len(CREDIT_ITEMS_BY_KEY)
MAX_MENTEES = 50
MAX_MENTEE_NAME_LENGTH = 60
MENTEE_FIELDS = ('mentee_name', 'mentee_start', 'mentee_end')
MAX_INTERVIEW_NAMES = 50
MAX_INTERVIEW_NAME_LENGTH = 60
INTERVIEW_NAME_FIELD = 'interview_name'
MENTORED_PUBLICATION_FIELDS = ('mentored_student', 'mentored_title', 'mentored_venue')
MENTORED_PUBLICATION_LENGTHS = (120, 300, 200)
MAX_MENTORED_PUBLICATIONS = 20
MENTORED_DIRECTION_FIELD = 'mentored_direction'
MAX_MENTORED_DIRECTION_LENGTH = 200
_MENTEE_REQUIRED = '请为带教事项填写至少一位被带教同学及其带教日期。'
_INTERVIEW_REQUIRED = '请至少填写一位被面试同学的姓名。'
_MENTORED_PUBLICATION_REQUIRED = '请填写所带学生姓名、论文题目和发表期刊或会议。'
_MENTORED_FRONTIER_REQUIRED = '请填写所带学生姓名、论文题目、发表期刊或会议及对应的前沿方向。'
_MENTORED_PAPER_ITEMS = {MENTORED_PAPER, MENTORED_FRONTIER_PAPER}
_OPERATIONS_BASE_ITEMS = {'operations-rota', 'operations-expenses', 'operations-procurement', 'operations-signatures'}
_OPERATIONS_ACTIVITY = 'operations-activity-coordination'
_EVENT_ORGANIZING_ITEMS = {'event-organizing-short', 'event-organizing-day'}
_MAX_COEFFICIENT_CHARS = 16 * 1024
COEFFICIENT_PATTERN = r'[+]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+|[0-9]+[ ]*\/[ ]*0*[1-9][0-9]*)'
_COEFFICIENT_INPUT = re.compile(COEFFICIENT_PATTERN)
_DECIMAL_INPUT = re.compile(r'[+]?(?:[0-9]+(?:\.[0-9]{0,4})?|\.[0-9]{1,4})')
_REQUEST_TOKEN = re.compile(r'[A-Za-z0-9_-]{1,128}')
_ITEM_KEY = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
_ACTIVITY_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
_POINTS_PLACES = 4
_HALF_POINT_UNITS = 5 * 10 ** (_POINTS_PLACES - 1)
_MAX_POINTS = Decimal('1000000')
_MAX_REQUEST_ID = 2**63 - 1
_DETAIL_COLUMNS = ('mentee_periods', 'interview_names', 'mentored_publication')
_ADMIN_EDIT_COLUMNS = ('original_member_name', 'original_item_key', 'original_request_token',
                       'admin_edited_by', 'admin_edited_at')
_SUBMISSION_COLUMNS = ('requested_units', 'reason', 'item_key', 'start_date', 'end_date', *_DETAIL_COLUMNS)
_REQUEST_COLUMNS = (
    'id, member_name, requested_units, reason, submitted_at, '
    'coefficient_text, review_reason, reviewed_by, reviewed_at, item_key, item_label, '
    'start_date, end_date, revision, withdrawn_at, admin_edited_by, admin_edited_at, ' + ', '.join(_DETAIL_COLUMNS)
)
_ORIGINAL_MEMBER = 'COALESCE(original_member_name, member_name)'
_ORIGINAL_TOKEN = 'COALESCE(original_request_token, request_token)'
_ORIGINAL_ITEM = 'CASE WHEN original_member_name IS NULL THEN item_key ELSE original_item_key END'
_REPLAY_COLUMNS = f'{_REQUEST_COLUMNS}, deleted_at, submission_fingerprint, {_ORIGINAL_ITEM} AS replay_item_key'
_OPTIONAL_COLUMNS = (
    'item_key', 'item_label', 'batch_token', 'start_date', 'end_date',
    'deleted_at', 'deleted_by', 'revision', 'withdrawn_at', 'submission_fingerprint', *_DETAIL_COLUMNS, *_ADMIN_EDIT_COLUMNS,
)
_TABLE_SCHEMA = '''
    CREATE TABLE {table_name} (
        id INTEGER PRIMARY KEY,
        member_name TEXT NOT NULL,
        requested_units INTEGER NOT NULL CHECK (
            typeof(requested_units) = 'integer' AND requested_units BETWEEN 1 AND 10000000000
        ),
        reason TEXT NOT NULL,
        request_token TEXT NOT NULL,
        submitted_at TEXT NOT NULL,
        coefficient_text TEXT,
        review_reason TEXT,
        reviewed_by TEXT,
        reviewed_at TEXT,
        item_key TEXT,
        item_label TEXT,
        batch_token TEXT,
        start_date TEXT,
        end_date TEXT,
        mentee_periods TEXT,
        interview_names TEXT,
        mentored_publication TEXT,
        revision INTEGER NOT NULL DEFAULT 0 CHECK (typeof(revision) = 'integer' AND revision >= 0),
        withdrawn_at TEXT,
        submission_fingerprint TEXT,
        original_member_name TEXT,
        original_item_key TEXT,
        original_request_token TEXT,
        admin_edited_by TEXT,
        admin_edited_at TEXT,
        deleted_at TEXT,
        deleted_by TEXT CHECK ((deleted_at IS NULL) = (deleted_by IS NULL)),
        UNIQUE (member_name, request_token),
        CHECK (
            (coefficient_text IS NULL AND review_reason IS NULL AND reviewed_by IS NULL AND reviewed_at IS NULL)
            OR (coefficient_text IS NOT NULL AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)
        )
    )
'''

CreditPoints = Decimal | Fraction


@dataclass(frozen=True)
class MenteePeriod:
    name: str
    start_date: str
    end_date: str
    months: int

    @property
    def points(self) -> Decimal:
        return _from_fixed_units(self.months * _HALF_POINT_UNITS)


@dataclass(frozen=True)
class MentoredPublication:
    student_name: str
    title: str
    venue: str
    direction: str | None = None


@dataclass(frozen=True)
class CreditRequest:
    id: int
    member_name: str
    requested_points: Decimal
    reason: str
    submitted_at: str
    coefficient: CreditPoints | None
    review_reason: str | None
    reviewed_by: str | None
    reviewed_at: str | None
    item_key: str | None = None
    item_label: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    mentee_periods: tuple[MenteePeriod, ...] = ()
    interview_names: tuple[str, ...] = ()
    mentored_publication: MentoredPublication | None = None
    revision: int = 0
    withdrawn_at: str | None = None
    mentored_publications: tuple[MentoredPublication, ...] = ()
    coefficient_text: str | None = None
    admin_edited_by: str | None = None
    admin_edited_at: str | None = None

    def __post_init__(self):
        if self.mentored_publications:
            object.__setattr__(self, 'mentored_publication', self.mentored_publications[0])
        elif self.mentored_publication is not None:
            object.__setattr__(self, 'mentored_publications', (self.mentored_publication,))

    @property
    def pending(self) -> bool:
        return self.coefficient is None and self.withdrawn_at is None

    @property
    def approved_points(self) -> CreditPoints | None:
        if self.coefficient is None:
            return None
        return _product_points(self.requested_points, self.coefficient)


class CreditOverlapError(ValueError):
    """The claimed activity or credit period is already represented by another entry."""

    kind = 'duplicate'

    def __init__(self, message, *, kind=None):
        super().__init__(message)
        if kind is not None:
            self.kind = kind


class ProjectParticipationOverlap(CreditOverlapError):
    """A member already has a project participation request in the same mode and date range."""

    kind = 'project'


class MonthlyDurationError(ValueError):
    """A monthly credit request needs a valid service period."""


class MentoringCreditError(ValueError):
    """A mentoring application needs correction before it can be submitted."""


class InterviewCreditError(ValueError):
    """An interview application needs correction before it can be submitted."""


class MentoredPublicationError(ValueError):
    """A mentored publication application needs its publication details."""


_REQUIRED_ITEM_DETAILS = {
    MENTOR_MONTHLY: (MentoringCreditError, _MENTEE_REQUIRED),
    RECRUITMENT_INTERVIEW: (InterviewCreditError, _INTERVIEW_REQUIRED),
    MENTORED_PAPER: (MentoredPublicationError, _MENTORED_PUBLICATION_REQUIRED),
    MENTORED_FRONTIER_PAPER: (MentoredPublicationError, _MENTORED_FRONTIER_REQUIRED),
}


def _require_item_details(item_key, provided=False):
    if not provided and item_key in _REQUIRED_ITEM_DETAILS:
        error, message = _REQUIRED_ITEM_DETAILS[item_key]
        raise error(message)


@dataclass(frozen=True)
class _CreditClaim:
    item_key: str | None
    reason: str
    dates: tuple[str, str] | None
    mentees: tuple[tuple[str, tuple[str, str]], ...]
    interviewees: tuple[str, ...]
    papers: tuple[tuple[str, str], ...]


def _normalized_text(text, separator=' '):
    return separator.join(normalize('NFKC', text).casefold().split())


def _claim(item_key, reason, start_date, end_date, mentee_periods=(), interview_names=(), mentored_publications=()):
    return _CreditClaim(
        item_key, _normalized_text(reason), (start_date, end_date) if start_date and end_date else None,
        tuple((_normalized_text(period.name, ''), (period.start_date, period.end_date)) for period in mentee_periods),
        tuple(_normalized_text(name, '') for name in interview_names),
        tuple((_normalized_text(paper.title), _normalized_text(paper.venue)) for paper in mentored_publications),
    )


def _record_claim(record):
    return _claim(record.item_key, record.reason, record.start_date, record.end_date,
                  record.mentee_periods, record.interview_names, record.mentored_publications)


def _overlapping_dates(left, right):
    if left is None or right is None:
        return None
    start, end = max(left[0], right[0]), min(left[1], right[1])
    return f'{start} 至 {end}' if start <= end else None


def _same_mentee_dates(left, right):
    name, dates = left
    other_name, other_dates = right
    return _overlapping_dates(dates, other_dates) if name == other_name else None


def _internal_credit_conflict(claim):
    for (first, left), (second, right) in combinations(enumerate(claim.mentees, 1), 2):
        if dates := _same_mentee_dates(left, right):
            return CreditOverlapError(f'第 {first} 行和第 {second} 行填写了同一位被带教同学，带教日期重叠（{dates}）。',
                                      kind='mentoring')
    if len(set(claim.interviewees)) != len(claim.interviewees):
        return CreditOverlapError('同一条面试申请内只能填写同一位面试同学一次。', kind='interview')
    if len(set(claim.papers)) != len(claim.papers):
        return CreditOverlapError('同一条带教论文申请内，标题和发表期刊或会议相同的论文只能填写一次。',
                                  kind='mentored-paper')
    return None


def _monthly_overlap_group(item_key):
    item = CREDIT_ITEMS_BY_KEY.get(item_key)
    if item is None:
        return None
    if item.participation_mode is not None:
        return 'project', item.participation_mode
    if item.group == RESOURCES:
        return 'resources', None
    if item_key in _OPERATIONS_BASE_ITEMS:
        return 'operations', None
    if item_key == _OPERATIONS_ACTIVITY:
        return 'activity-coordination', None
    return None


_MONTHLY_OVERLAP_MESSAGES = {
    'resources': '公共资源维护的基础积分在同一时段只能申请一次。',
    'operations': '组务轮值与运行协调的基础积分在同一时段只能申请一次。',
    'activity-coordination': '组内活动安排与人员通知在同一时段只能申请一次。',
}


def _between_credit_claims(claim, other):
    if claim.mentees and other.mentees:
        for position, mentee in enumerate(claim.mentees, 1):
            for existing in other.mentees:
                if dates := _same_mentee_dates(mentee, existing):
                    return CreditOverlapError(f'第 {position} 行的被带教同学已有重叠的带教日期（{dates}）。', kind='mentoring')
        return None
    if claim.papers and other.papers:
        if not set(claim.papers).isdisjoint(other.papers):
            return CreditOverlapError('这篇带教论文已申请过积分。同一篇论文只能选普通或前沿方向其中一项。', kind='mentored-paper')
        return None

    dates = _overlapping_dates(claim.dates, other.dates)
    if dates is None:
        return None
    group = _monthly_overlap_group(claim.item_key)
    if group is not None and group == _monthly_overlap_group(other.item_key):
        kind, _ = group
        if kind == 'project':
            label = CREDIT_ITEMS_BY_KEY[other.item_key].label
            return ProjectParticipationOverlap(
                f'服务日期与项目「{label}」重叠（{dates}）。同一时段每类项目参与积分最多计一项。'
            )
        return CreditOverlapError(f'服务日期重叠（{dates}）。{_MONTHLY_OVERLAP_MESSAGES[kind]}', kind=kind)

    if not claim.reason or claim.reason != other.reason:
        return None
    if claim.interviewees and other.interviewees:
        if not set(claim.interviewees).isdisjoint(other.interviewees):
            return CreditOverlapError(f'相同面试同学和申请理由已有日期重叠的申请（{dates}）。', kind='interview')
        return None
    if claim.item_key in _EVENT_ORGANIZING_ITEMS and other.item_key in _EVENT_ORGANIZING_ITEMS:
        return CreditOverlapError(f'这项活动已有申请理由相同、日期重叠的记录（{dates}）。组织同一活动只能按一种方式计分。',
                                  kind='event-organizing')
    if claim.item_key == other.item_key:
        return CreditOverlapError(f'该事项已有申请理由相同、日期重叠的记录（{dates}）。请勿重复申请。')
    return None


def _occupies_credit(record, *, include_pending=True):
    if record.withdrawn_at is not None:
        return False
    return include_pending if record.coefficient is None else record.coefficient > 0


def find_credit_conflicts(records: Iterable[CreditRequest]) -> dict[int, CreditOverlapError]:
    """Find one conflict per affected request ID among supplied nondeleted records."""
    by_member = {}
    conflicts = {}
    for record in records:
        if not _occupies_credit(record):
            continue
        claim = _record_claim(record)
        if conflict := _internal_credit_conflict(claim):
            conflicts[record.id] = conflict
        earlier = by_member.setdefault(record.member_name, [])
        for other_id, other in earlier:
            if conflict := _between_credit_claims(claim, other):
                conflicts.setdefault(record.id, conflict)
                conflicts.setdefault(other_id, conflict)
        earlier.append((record.id, claim))
    return conflicts


def _check_credit_overlap(db, member_name, claim, *, include_pending=True, exclude_request_id=None):
    if conflict := _internal_credit_conflict(claim):
        raise conflict
    active = db.execute(f'''
        SELECT {_REQUEST_COLUMNS} FROM credit_requests
        WHERE member_name = ? AND deleted_at IS NULL AND withdrawn_at IS NULL
              AND (? IS NULL OR id <> ?) AND (? OR coefficient_text IS NOT NULL)
        ORDER BY start_date, id
    ''', (member_name, exclude_request_id, exclude_request_id, include_pending)).fetchall()
    for row in active:
        record = _credit_request(row)
        if _occupies_credit(record, include_pending=include_pending):
            if conflict := _between_credit_claims(claim, _record_claim(record)):
                raise conflict


def _product_points(points: Decimal, coefficient: CreditPoints) -> CreditPoints:
    if isinstance(coefficient, Fraction):
        return Fraction(points) * coefficient
    precision = len(points.as_tuple().digits) + len(coefficient.as_tuple().digits)
    with localcontext(Context(prec=precision)):
        return points * coefficient


def sum_points(values: Iterable[CreditPoints]) -> CreditPoints:
    total = Decimal(0)
    for value in values:
        if isinstance(total, Fraction) or isinstance(value, Fraction):
            total = Fraction(total) + Fraction(value)
            continue
        exponent = min(total.as_tuple().exponent, value.as_tuple().exponent)
        # Align both operands and allow one more digit for a carry.
        precision = max(total.adjusted(), value.adjusted()) - exponent + 2
        with localcontext(Context(prec=precision)):
            total += value
    return total


def _fixed_units(value, label, minimum, maximum):
    if isinstance(value, str):
        value = value.strip()
        if len(value) > 32 or not _DECIMAL_INPUT.fullmatch(value):
            raise ValueError(f'{label} must have at most four decimal places.')
        number = Decimal(value)
    elif type(value) is int:
        if not minimum <= value <= maximum:
            raise ValueError(f'{label} must be between {minimum} and {maximum}.')
        number = Decimal(value)
    elif isinstance(value, Decimal):
        number = value
    else:
        raise ValueError(f'{label} must be an exact decimal.')

    if not number.is_finite() or not minimum <= number <= maximum:
        raise ValueError(f'{label} must be between {minimum} and {maximum}.')
    _, digits, exponent = number.as_tuple()
    if exponent < -_POINTS_PLACES:
        raise ValueError(f'{label} must have at most four decimal places.')
    if not number:
        return 0

    significand = int(''.join(str(digit) for digit in digits))
    return significand * 10 ** (exponent + _POINTS_PLACES)


def _from_fixed_units(units):
    return Decimal(f'{units}e-{_POINTS_PLACES}')


def _coefficient_text(value):
    error = 'Coefficient must be a finite nonnegative decimal or fraction within the review form size limit.'
    if isinstance(value, Fraction):
        if value < 0 or max(value.numerator.bit_length(), value.denominator.bit_length()) > _MAX_COEFFICIENT_CHARS * 4:
            raise ValueError(error)
        value = f'{Decimal(value.numerator):f}/{Decimal(value.denominator):f}'
    if isinstance(value, str):
        value = value.strip()
        if len(value) <= _MAX_COEFFICIENT_CHARS and _COEFFICIENT_INPUT.fullmatch(value):
            return value
        raise ValueError(error)
    if type(value) is int and value.bit_length() <= _MAX_COEFFICIENT_CHARS * 4:
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError(error)
    if value.is_zero():
        return '0'
    _, digits, exponent = value.as_tuple()
    if len(digits) + max(exponent, 0) > _MAX_COEFFICIENT_CHARS or -exponent > _MAX_COEFFICIENT_CHARS:
        raise ValueError(error)
    text = format(value, 'f')
    if len(text) > _MAX_COEFFICIENT_CHARS:
        raise ValueError(error)
    return text


def _parse_coefficient(text: str) -> CreditPoints:
    if '/' not in text:
        return Decimal(text)
    numerator, denominator = text.split('/', 1)
    # Decimal preserves exact integer digits and avoids Python's digit limit for int strings.
    return Fraction(int(Decimal(numerator)), int(Decimal(denominator)))


def _required_text(value, label, limit):
    if not isinstance(value, str):
        raise ValueError(f'{label} must contain 1–{limit} characters.')
    value = value.strip()
    if not 1 <= len(value) <= limit or '\x00' in value:
        raise ValueError(f'{label} must contain 1–{limit} characters.')
    return value


def _validate_request_token(token):
    if not isinstance(token, str) or not _REQUEST_TOKEN.fullmatch(token):
        raise ValueError('Invalid request token.')


def _validate_request_id(request_id):
    if type(request_id) is not int or not 1 <= request_id <= _MAX_REQUEST_ID:
        raise ValueError('Invalid request ID.')


def _validate_revision(revision):
    if type(revision) is not int or not 0 <= revision <= _MAX_REQUEST_ID:
        raise ValueError('Invalid request revision.')


def _requested_values(requested_points, reason):
    units = _fixed_units(requested_points, 'Requested points', Decimal('0.0001'), _MAX_POINTS)
    return units, _required_text(reason, 'Request reason', 1000)


def _validated_label(item_key, item_label):
    if item_key is not None or item_label is not None:
        if not isinstance(item_key, str) or len(item_key) > 128 or not _ITEM_KEY.fullmatch(item_key):
            raise ValueError('Invalid credit item key.')
        return _required_text(item_label, 'Credit item label', 300)
    return None


def _activity_dates(start_date, end_date):
    if not all(isinstance(value, str) and _ACTIVITY_DATE.fullmatch(value) for value in (start_date, end_date)):
        raise ValueError('Both activity dates must use YYYY-MM-DD format.')
    try:
        return date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError as error:
        raise ValueError('Enter valid activity dates.') from error


def validate_credit_dates(start_date, end_date) -> tuple[str, str]:
    start, end = _activity_dates(start_date, end_date)
    if end < start:
        raise ValueError('The activity end date must be on or after the start date.')
    return start_date, end_date


def _submission_dates(start_date=None, end_date=None):
    if start_date is None and end_date is None:
        return None, None
    return validate_credit_dates(start_date, end_date)


def _duration_months(start, end, *, round_up=False):
    # Use the exclusive end to count a period ending the day before an anniversary.
    if end == date.max:
        year, month, day = end.year + 1, 1, 1
    else:
        exclusive_end = end + timedelta(days=1)
        year, month, day = exclusive_end.year, exclusive_end.month, exclusive_end.day
    months = (year - start.year) * 12 + month - start.month
    anniversary_day = min(start.day, monthrange(year, month)[1])
    if round_up:
        return months + (day > anniversary_day)
    return months - (day < anniversary_day)


def _monthly_item(item_key):
    item = CREDIT_ITEMS_BY_KEY.get(item_key)
    return item if item is not None and item.points_per_month is not None else None


def _monthly_duration_points(item, start_date, end_date):
    if not start_date or not end_date:
        raise MonthlyDurationError('请选择服务的开始日期和结束日期。')
    try:
        start, end = _activity_dates(start_date, end_date)
    except ValueError:
        raise MonthlyDurationError('请选择有效的开始日期和结束日期。') from None
    if end < start:
        raise MonthlyDurationError('结束日期不能早于开始日期。')
    months = _duration_months(start, end)
    if not months:
        raise MonthlyDurationError('所填服务时段不足一个完整月，本次申请没有可计积分。')
    if item.required_months is not None and months != item.required_months:
        raise MonthlyDurationError(f'此项目事项需填写恰好 {item.required_months} 个完整月的参与日期。')
    points = item.points_per_month * months
    if points > _MAX_POINTS:
        raise MonthlyDurationError('本次申请的积分超出可提交范围。')
    return points


def _mentee_periods(rows, *, round_up=True):
    try:
        rows = iter(rows)
    except TypeError:
        raise MentoringCreditError(_MENTEE_REQUIRED) from None
    periods = []
    for row in rows:
        if len(periods) == MAX_MENTEES:
            raise MentoringCreditError(f'每条带教申请最多填写 {MAX_MENTEES} 位同学。')
        if not isinstance(row, (tuple, list)) or len(row) != len(MENTEE_FIELDS):
            raise MentoringCreditError('请填写每位被带教同学的姓名、开始日期和结束日期。')
        name, start_date, end_date = row
        if not isinstance(name, str) or not name.strip():
            raise MentoringCreditError('请填写每位被带教同学的姓名。')
        try:
            name = _required_text(name, 'Mentee name', MAX_MENTEE_NAME_LENGTH)
        except ValueError:
            raise MentoringCreditError(f'被带教同学姓名须为 1 至 {MAX_MENTEE_NAME_LENGTH} 个有效字符。') from None
        if not start_date or not end_date:
            raise MentoringCreditError('请填写每位被带教同学的开始和结束日期。')
        try:
            start, end = _activity_dates(start_date, end_date)
        except ValueError:
            raise MentoringCreditError('请选择有效的带教开始和结束日期。') from None
        if end < start:
            raise MentoringCreditError('带教结束日期不能早于开始日期。')
        months = _duration_months(start, end, round_up=round_up)
        periods.append(MenteePeriod(name, start_date, end_date, months))
    if not periods:
        raise MentoringCreditError(_MENTEE_REQUIRED)
    return periods


def _mentoring_dates(periods):
    return min(period.start_date for period in periods), max(period.end_date for period in periods)


def _mentee_snapshot(periods):
    return json.dumps([asdict(period) for period in periods], ensure_ascii=False, separators=(',', ':'))


def _mentoring_points(periods):
    months = sum(period.months for period in periods)
    if not months:
        raise MentoringCreditError('本次申请没有可计的带教积分。')
    points = _from_fixed_units(months * _HALF_POINT_UNITS)
    if points > _MAX_POINTS:
        raise MentoringCreditError('本次带教申请的积分超出可提交范围。')
    return points


def _interview_names(names):
    if isinstance(names, (str, bytes, Mapping, Set)):
        raise InterviewCreditError(_INTERVIEW_REQUIRED)
    try:
        names = iter(names)
    except TypeError:
        raise InterviewCreditError(_INTERVIEW_REQUIRED) from None
    normalized = []
    for name in names:
        if len(normalized) == MAX_INTERVIEW_NAMES:
            raise InterviewCreditError(f'每条面试申请最多填写 {MAX_INTERVIEW_NAMES} 人次。')
        if not isinstance(name, str) or not name.strip():
            raise InterviewCreditError('请填写每位被面试同学的姓名。')
        try:
            normalized.append(_required_text(name, 'Interviewee name', MAX_INTERVIEW_NAME_LENGTH))
        except ValueError:
            raise InterviewCreditError(f'被面试同学姓名须为 1 至 {MAX_INTERVIEW_NAME_LENGTH} 个有效字符。') from None
    if not normalized:
        raise InterviewCreditError(_INTERVIEW_REQUIRED)
    return normalized


def _mentored_publication(values, *, direction_required=False):
    if not isinstance(values, (tuple, list)) or len(values) not in (3, 4):
        raise MentoredPublicationError(_MENTORED_PUBLICATION_REQUIRED)
    labels = ('所带学生姓名', '论文题目', '发表期刊或会议')
    normalized = []
    for value, label, limit in zip(values, labels, MENTORED_PUBLICATION_LENGTHS):
        if not isinstance(value, str) or not value.strip():
            raise MentoredPublicationError(f'请填写{label}。')
        try:
            normalized.append(_required_text(value, label, limit))
        except ValueError:
            raise MentoredPublicationError(f'{label}须为 1 至 {limit} 个有效字符。') from None
    direction = values[3] if len(values) == 4 else None
    if isinstance(direction, str):
        direction = direction.strip() or None
    if direction is None and direction_required:
        raise MentoredPublicationError('请填写论文对应的前沿方向。')
    if direction is not None:
        try:
            direction = _required_text(direction, '前沿方向', MAX_MENTORED_DIRECTION_LENGTH)
        except ValueError:
            raise MentoredPublicationError(f'前沿方向须为 1 至 {MAX_MENTORED_DIRECTION_LENGTH} 个有效字符。') from None
    return MentoredPublication(*normalized, direction)


def _mentored_publication_rows(rows, item_key):
    if isinstance(rows, (str, bytes, Mapping, Set)):
        raise MentoredPublicationError('请至少填写一篇带教论文的信息。')
    try:
        rows = iter(rows)
    except TypeError:
        raise MentoredPublicationError('请至少填写一篇带教论文的信息。') from None
    publications = []
    for row in rows:
        if len(publications) == MAX_MENTORED_PUBLICATIONS:
            raise MentoredPublicationError(f'每个带教论文事项最多填写 {MAX_MENTORED_PUBLICATIONS} 篇。')
        publications.append(_mentored_publication(row, direction_required=item_key == MENTORED_FRONTIER_PAPER))
    if not publications:
        raise MentoredPublicationError('请至少填写一篇带教论文的信息。')
    return publications


def _application_values(
    item_key, requested_points, reason, start_date, end_date, *,
    mentee_rows=None, interview_names=None, mentored_publication=None, mentored_publications=None, manual_points=False,
    round_up_mentoring=True,
):
    mentee_snapshot = interview_snapshot = publication_snapshot = None
    monthly_item = _monthly_item(item_key)
    if monthly_item is not None and not manual_points:
        requested_points = _monthly_duration_points(monthly_item, start_date, end_date)
    elif item_key == MENTOR_MONTHLY and mentee_rows is not None:
        periods = _mentee_periods(mentee_rows, round_up=round_up_mentoring)
        if not manual_points:
            requested_points = _mentoring_points(periods)
        start_date, end_date = _mentoring_dates(periods)
        mentee_snapshot = _mentee_snapshot(periods)
    else:
        start_date, end_date = _submission_dates(start_date, end_date)
    if item_key == RECRUITMENT_INTERVIEW and interview_names is not None:
        names = _interview_names(interview_names)
        if not manual_points:
            requested_points = _from_fixed_units(len(names) * _HALF_POINT_UNITS)
        interview_snapshot = json.dumps(names, ensure_ascii=False, separators=(',', ':'))
    if item_key == MENTORED_PAPER and mentored_publication is not None:
        if not isinstance(mentored_publication, (tuple, list)) or len(mentored_publication) != len(MENTORED_PUBLICATION_FIELDS):
            raise MentoredPublicationError(_MENTORED_PUBLICATION_REQUIRED)
        publication = _mentored_publication(mentored_publication)
        # Preserve the original object format and key order for existing submission tokens.
        legacy = {'student_name': publication.student_name, 'title': publication.title, 'venue': publication.venue}
        publication_snapshot = json.dumps(legacy, ensure_ascii=False, separators=(',', ':'))
    elif mentored_publications is not None and item_key in mentored_publications:
        papers = _mentored_publication_rows(mentored_publications[item_key], item_key)
        publication_snapshot = json.dumps([asdict(paper) for paper in papers], ensure_ascii=False, separators=(',', ':'))
    units, reason = _requested_values(requested_points, reason)
    return units, reason, start_date, end_date, (mentee_snapshot, interview_snapshot, publication_snapshot)


def _check_detail_items(
    item_keys, *, mentee_rows=None, interview_names=None, mentored_publication=None, mentored_publications=None,
):
    if mentee_rows is not None and MENTOR_MONTHLY not in item_keys:
        raise MentoringCreditError('请添加带教事项后再填写被带教同学的信息。')
    if interview_names is not None and RECRUITMENT_INTERVIEW not in item_keys:
        raise InterviewCreditError('请添加面试事项后再填写被面试同学的姓名。')
    if mentored_publication is not None and MENTORED_PAPER not in item_keys:
        raise MentoredPublicationError('请添加带教发表论文事项后再填写论文信息。')
    if mentored_publications is not None:
        if not isinstance(mentored_publications, Mapping) or any(
            key not in _MENTORED_PAPER_ITEMS or key not in item_keys for key in mentored_publications
        ):
            raise MentoredPublicationError('请添加对应的带教发表论文事项后再填写论文信息。')
        if mentored_publication is not None and MENTORED_PAPER in mentored_publications:
            raise MentoredPublicationError('同一带教事项只能使用一种论文填写方式。')


def _submission_values(row):
    return tuple(row[column] for column in _SUBMISSION_COLUMNS)


def _submission_fingerprint(values):
    canonical = json.dumps(values, ensure_ascii=True, separators=(',', ':')).encode('ascii')
    return sha256(canonical).hexdigest()


def _matches_original_submission(row, values):
    fingerprint = row['submission_fingerprint']
    if fingerprint is not None:
        return fingerprint == _submission_fingerprint(values)
    return _submission_values(row) == values


def _replays_application(row, item_key, requested_points, reason, start_date, end_date, **details):
    if _monthly_item(item_key) is not None and requested_points not in (None, ''):
        # A request made before monthly calculation may have a different original score.
        try:
            units, original_reason = _requested_values(requested_points, reason)
            original_start, original_end = _submission_dates(start_date, end_date)
        except ValueError:
            pass
        else:
            original = (units, original_reason, item_key, original_start, original_end, *((None,) * len(_DETAIL_COLUMNS)))
            if _matches_original_submission(row, original):
                return True
    if item_key == MENTOR_MONTHLY and details.get('mentee_rows') is not None:
        # A retry may refer to a submission whose partial months were rounded down.
        try:
            details['mentee_rows'], legacy_rows = tee(details['mentee_rows'])
        except TypeError:
            raise MentoringCreditError(_MENTEE_REQUIRED) from None
        try:
            units, original_reason, original_start, original_end, snapshots = _application_values(
                item_key, requested_points, reason, start_date, end_date,
                **(details | {'mentee_rows': legacy_rows}), round_up_mentoring=False,
            )
        except MentoringCreditError:
            pass
        else:
            original = (units, original_reason, item_key, original_start, original_end, *snapshots)
            if _matches_original_submission(row, original):
                return True
    units, reason, start_date, end_date, snapshots = _application_values(
        item_key, requested_points, reason, start_date, end_date, **details,
    )
    return _matches_original_submission(row, (units, reason, item_key, start_date, end_date, *snapshots))


def _utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _review_timestamp(value, label) -> datetime:
    value = _required_text(value, label, 64)
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise ValueError(f'{label} must be an ISO timestamp with a UTC offset.')


def _review_reason(value):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    return _required_text(value, 'Review reason', 1000)


def _credit_details(snapshots):
    periods, interview_names, publication = snapshots
    papers = json.loads(publication) if publication is not None else []
    if isinstance(papers, dict):
        papers = [papers]
    return (
        tuple(MenteePeriod(**period) for period in json.loads(periods)) if periods is not None else (),
        tuple(json.loads(interview_names)) if interview_names is not None else (),
        tuple(MentoredPublication(**paper) for paper in papers),
    )


def _credit_request(row):
    coefficient = row['coefficient_text']
    mentee_periods, interview_names, mentored_publications = _credit_details(tuple(row[column] for column in _DETAIL_COLUMNS))
    return CreditRequest(
        id=row['id'],
        member_name=row['member_name'],
        requested_points=_from_fixed_units(row['requested_units']),
        reason=row['reason'],
        submitted_at=row['submitted_at'],
        coefficient=None if coefficient is None else _parse_coefficient(coefficient),
        review_reason=row['review_reason'],
        reviewed_by=row['reviewed_by'],
        reviewed_at=row['reviewed_at'],
        item_key=row['item_key'],
        item_label=row['item_label'],
        start_date=row['start_date'],
        end_date=row['end_date'],
        mentee_periods=mentee_periods,
        interview_names=interview_names,
        mentored_publications=mentored_publications,
        revision=row['revision'],
        withdrawn_at=row['withdrawn_at'],
        coefficient_text=coefficient,
        admin_edited_by=row['admin_edited_by'],
        admin_edited_at=row['admin_edited_at'],
    )


def _migrate_coefficients(db, columns):
    db.execute(_TABLE_SCHEMA.format(table_name='credit_requests_migrated'))
    available = {name: name for name in columns}
    available['revision'] = 'COALESCE(revision, 0)' if 'revision' in columns else '0'
    metadata = ', '.join(available.get(name, 'NULL') for name in _OPTIONAL_COLUMNS)
    db.execute(f'''
        INSERT INTO credit_requests_migrated (
            id, member_name, requested_units, reason, request_token, submitted_at,
            coefficient_text, review_reason, reviewed_by, reviewed_at, {', '.join(_OPTIONAL_COLUMNS)}
        )
        SELECT id, member_name, requested_units, reason, request_token, submitted_at,
               CASE WHEN coefficient_units IS NOT NULL
                    THEN printf('%d.%04d', coefficient_units / 10000, coefficient_units % 10000)
               END,
               review_reason, reviewed_by, reviewed_at, {metadata}
        FROM credit_requests
    ''')
    db.execute('DROP TABLE credit_requests')
    db.execute('ALTER TABLE credit_requests_migrated RENAME TO credit_requests')


class CreditRequests:
    def __init__(self, database_path):
        self.database_path = database_path
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(credit_requests)')}
            if not columns:
                db.execute(_TABLE_SCHEMA.format(table_name='credit_requests'))
            elif 'coefficient_units' in columns:
                _migrate_coefficients(db, columns)
            else:
                for column in (*_DETAIL_COLUMNS, 'withdrawn_at', 'submission_fingerprint', *_ADMIN_EDIT_COLUMNS):
                    if column not in columns:
                        db.execute(f'ALTER TABLE credit_requests ADD COLUMN {column} TEXT')
                if 'revision' not in columns:
                    db.execute('''ALTER TABLE credit_requests ADD COLUMN revision INTEGER NOT NULL DEFAULT 0
                                  CHECK (typeof(revision) = 'integer' AND revision >= 0)''')
                if 'deleted_at' not in columns:
                    db.execute('ALTER TABLE credit_requests ADD COLUMN deleted_at TEXT')
                if 'deleted_by' not in columns:
                    db.execute('''
                        ALTER TABLE credit_requests ADD COLUMN deleted_by TEXT
                        CHECK ((deleted_at IS NULL) = (deleted_by IS NULL))
                    ''')
            db.execute('''
                CREATE INDEX IF NOT EXISTS credit_requests_member_id
                    ON credit_requests (member_name, id DESC)
            ''')
            db.execute(f'''
                CREATE UNIQUE INDEX IF NOT EXISTS credit_requests_original_token
                    ON credit_requests ({_ORIGINAL_MEMBER}, {_ORIGINAL_TOKEN})
            ''')
            db.execute(f'''
                CREATE INDEX IF NOT EXISTS credit_requests_original_batch
                    ON credit_requests ({_ORIGINAL_MEMBER}, batch_token)
                    WHERE batch_token IS NOT NULL
            ''')

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.database_path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def submit(
        self, member_name, requested_points, reason, request_token, *,
        item_key=None, item_label=None, start_date=None, end_date=None,
    ) -> CreditRequest:
        member_name = _required_text(member_name, 'Member name', 40)
        item_label = _validated_label(item_key, item_label)
        _validate_request_token(request_token)

        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute(
                f'SELECT 1 FROM credit_requests WHERE {_ORIGINAL_MEMBER} = ? AND batch_token = ? LIMIT 1',
                (member_name, request_token),
            ).fetchone():
                raise ValueError('Request token is already associated with a different submission.')
            query = (f'SELECT {_REPLAY_COLUMNS} FROM credit_requests '
                     f'WHERE {_ORIGINAL_MEMBER} = ? AND {_ORIGINAL_TOKEN} = ?')
            row = db.execute(query, (member_name, request_token)).fetchone()
            if row is None:
                _require_item_details(item_key)
                units, reason, start_date, end_date, _ = _application_values(
                    item_key, requested_points, reason, start_date, end_date,
                )
                if start_date is None:
                    raise ValueError('Both activity dates are required.')
                _check_credit_overlap(db, member_name, _claim(item_key, reason, start_date, end_date))
                db.execute('''
                    INSERT INTO credit_requests (
                        member_name, requested_units, reason, request_token, submitted_at,
                        item_key, item_label, start_date, end_date
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (member_name, units, reason, request_token, _utc_timestamp(),
                      item_key, item_label, start_date, end_date))
                row = db.execute(query, (member_name, request_token)).fetchone()
            elif row['replay_item_key'] != item_key or not _replays_application(
                row, item_key, requested_points, reason, start_date, end_date,
            ):
                raise ValueError('Request token is already associated with a different submission.')
            if row['deleted_at'] is not None:
                raise ValueError('This credit request was deleted.')
            return _credit_request(row)

    def submit_batch(
        self, member_name, entries, request_token, *, mentee_rows=None, interview_names=None, mentored_publication=None,
        mentored_publications=None,
    ) -> list[CreditRequest]:
        member_name = _required_text(member_name, 'Member name', 40)
        _validate_request_token(request_token)
        try:
            entries = iter(entries)
        except TypeError as error:
            raise ValueError('Credit entries must be iterable.') from error

        details = {'mentee_rows': mentee_rows, 'interview_names': interview_names,
                   'mentored_publication': mentored_publication, 'mentored_publications': mentored_publications}
        applications = {}
        for entry in entries:
            if len(applications) >= MAX_BATCH_ITEMS:
                raise ValueError(f'A credit submission may contain at most {MAX_BATCH_ITEMS} items.')
            if not isinstance(entry, (tuple, list)) or len(entry) not in (4, 6):
                raise ValueError('Each entry must contain a credit item, label, points, reason and activity dates.')
            item_key, item_label, requested_points, reason, *dates = entry
            if not isinstance(item_key, str):
                raise ValueError('Each entry must identify a credit item.')
            if item_key in applications:
                raise ValueError('A credit item may only be submitted once per batch.')
            start_date, end_date = dates or (None, None)
            item_label = _validated_label(item_key, item_label)
            applications[item_key] = (requested_points, reason, item_label, start_date, end_date)
        if not applications:
            raise ValueError('Select at least one credit item.')
        _check_detail_items(applications, **details)

        query = f'''
            SELECT {_REPLAY_COLUMNS} FROM credit_requests
            WHERE {_ORIGINAL_MEMBER} = ? AND batch_token = ? ORDER BY id
        '''
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute(
                f'SELECT 1 FROM credit_requests WHERE {_ORIGINAL_MEMBER} = ? AND {_ORIGINAL_TOKEN} = ?',
                (member_name, request_token),
            ).fetchone():
                raise ValueError('Request token is already associated with a different submission.')
            rows = db.execute(query, (member_name, request_token)).fetchall()
            if rows:
                previous = {row['replay_item_key']: row for row in rows}
                if previous.keys() != applications.keys() or any(
                    not _replays_application(previous[key], key, points, reason, start_date, end_date, **details)
                    for key, (points, reason, _, start_date, end_date) in applications.items()
                ):
                    raise ValueError('Request token is already associated with a different submission.')
                return [_credit_request(row) for row in rows if row['deleted_at'] is None]

            submitted_at = _utc_timestamp()
            for item_key, (points, reason, label, start_date, end_date) in applications.items():
                units, reason, start_date, end_date, snapshots = _application_values(
                    item_key, points, reason, start_date, end_date, **details,
                )
                _require_item_details(item_key, any(snapshots))
                if start_date is None:
                    raise ValueError('Both activity dates are required for each credit item.')
                claim = _claim(item_key, reason, start_date, end_date, *_credit_details(snapshots))
                _check_credit_overlap(db, member_name, claim)
                # A period keeps internal row tokens distinct from submitter-supplied tokens.
                db.execute('''
                    INSERT INTO credit_requests (
                        member_name, requested_units, reason, request_token, submitted_at,
                        item_key, item_label, batch_token, start_date, end_date,
                        mentee_periods, interview_names, mentored_publication
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (member_name, units, reason, f'{request_token}.{item_key}', submitted_at,
                      item_key, label, request_token, start_date, end_date, *snapshots))
            rows = db.execute(query, (member_name, request_token))
            return [_credit_request(row) for row in rows]

    def for_member(self, member_name) -> list[CreditRequest]:
        member_name = _required_text(member_name, 'Member name', 40)
        with self._connect() as db:
            rows = db.execute(
                f'SELECT {_REQUEST_COLUMNS} FROM credit_requests '
                'WHERE member_name = ? AND deleted_at IS NULL ORDER BY start_date DESC, id DESC',
                (member_name,),
            )
            return [_credit_request(row) for row in rows]

    def for_member_request(self, member_name, request_id) -> CreditRequest | None:
        member_name = _required_text(member_name, 'Member name', 40)
        _validate_request_id(request_id)
        with self._connect() as db:
            row = db.execute(f'''
                SELECT {_REQUEST_COLUMNS} FROM credit_requests
                WHERE id = ? AND member_name = ? AND deleted_at IS NULL
            ''', (request_id, member_name)).fetchone()
            return _credit_request(row) if row is not None else None

    def edit_pending(
        self, member_name, request_id, revision, requested_points, reason, start_date=None, end_date=None, *,
        mentee_rows=None, interview_names=None, mentored_publication=None, mentored_publications=None,
    ) -> CreditRequest | None:
        member_name = _required_text(member_name, 'Member name', 40)
        _validate_request_id(request_id)
        _validate_revision(revision)
        details = {'mentee_rows': mentee_rows, 'interview_names': interview_names,
                   'mentored_publication': mentored_publication, 'mentored_publications': mentored_publications}
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(f'''
                SELECT {_REQUEST_COLUMNS}, submission_fingerprint FROM credit_requests
                WHERE id = ? AND member_name = ? AND revision = ? AND deleted_at IS NULL
                      AND withdrawn_at IS NULL AND coefficient_text IS NULL
            ''', (request_id, member_name, revision)).fetchone()
            if row is None:
                return None
            if revision == _MAX_REQUEST_ID:
                raise ValueError('Request revision cannot be increased.')

            item_key = row['item_key']
            _check_detail_items((item_key,), **details)
            units, reason, start_date, end_date, snapshots = _application_values(
                item_key, requested_points, reason, start_date, end_date, **details,
            )
            _require_item_details(item_key, any(snapshots))
            if start_date is None:
                raise ValueError('Both activity dates are required.')
            claim = _claim(item_key, reason, start_date, end_date, *_credit_details(snapshots))
            _check_credit_overlap(db, member_name, claim, exclude_request_id=request_id)

            fingerprint = row['submission_fingerprint'] or _submission_fingerprint(_submission_values(row))
            db.execute('''
                UPDATE credit_requests
                SET requested_units = ?, reason = ?, start_date = ?, end_date = ?,
                    mentee_periods = ?, interview_names = ?, mentored_publication = ?,
                    revision = revision + 1, submission_fingerprint = ?
                WHERE id = ?
            ''', (units, reason, start_date, end_date, *snapshots, fingerprint, request_id))
            edited = db.execute(f'SELECT {_REQUEST_COLUMNS} FROM credit_requests WHERE id = ?', (request_id,)).fetchone()
            return _credit_request(edited)

    def withdraw_pending(self, member_name, request_id) -> bool:
        member_name = _required_text(member_name, 'Member name', 40)
        _validate_request_id(request_id)
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            update = db.execute('''
                UPDATE credit_requests SET withdrawn_at = ?
                WHERE id = ? AND member_name = ? AND deleted_at IS NULL
                      AND withdrawn_at IS NULL AND coefficient_text IS NULL
            ''', (_utc_timestamp(), request_id, member_name))
            return update.rowcount == 1

    def all(self) -> list[CreditRequest]:
        with self._connect() as db:
            rows = db.execute(f'''
                SELECT {_REQUEST_COLUMNS} FROM credit_requests
                WHERE deleted_at IS NULL ORDER BY start_date DESC, id DESC
            ''')
            return [_credit_request(row) for row in rows]

    def get_request(self, request_id) -> CreditRequest | None:
        _validate_request_id(request_id)
        with self._connect() as db:
            row = db.execute(f'''
                SELECT {_REQUEST_COLUMNS} FROM credit_requests WHERE id = ? AND deleted_at IS NULL
            ''', (request_id,)).fetchone()
            return _credit_request(row) if row is not None else None

    def edit_reviewed(
        self, request_id, revision, *, actor, member_name, item_key, item_label, requested_points, reason,
        start_date, end_date, submitted_at, reviewed_by, reviewed_at, review_reason='', coefficient=None,
        approved_points=None, mentee_rows=None, interview_names=None, mentored_publications=None,
        mentored_publication=None,
    ) -> CreditRequest | None:
        _validate_request_id(request_id)
        _validate_revision(revision)
        actor = _required_text(actor, 'Administrator name', 40)
        member_name = _required_text(member_name, 'Member name', 40)
        reviewed_by = _required_text(reviewed_by, 'Reviewer name', 40)
        submitted_at = _review_timestamp(submitted_at, 'Submission time')
        reviewed_at = _review_timestamp(reviewed_at, 'Review time')
        review_reason = _review_reason(review_reason)
        if (coefficient is None) == (approved_points is None):
            raise ValueError('Specify either a review coefficient or actual approved points.')
        if item_key is not None and not isinstance(item_key, str):
            raise ValueError('Invalid credit item key.')
        details = {'mentee_rows': mentee_rows, 'interview_names': interview_names,
                   'mentored_publication': mentored_publication, 'mentored_publications': mentored_publications}

        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(f'''
                SELECT {_REQUEST_COLUMNS}, request_token, submission_fingerprint FROM credit_requests
                WHERE id = ? AND revision = ? AND coefficient_text IS NOT NULL
                      AND deleted_at IS NULL AND withdrawn_at IS NULL
            ''', (request_id, revision)).fetchone()
            if row is None:
                return None
            if revision == _MAX_REQUEST_ID:
                raise ValueError('Request revision cannot be increased.')
            if reviewed_at < submitted_at:
                raise ValueError('Review time cannot be earlier than submission time.')

            keep_item = item_key == row['item_key']
            if item_key not in CREDIT_ITEMS_BY_KEY:
                if not keep_item or (item_label is not None and item_label != row['item_label']):
                    raise ValueError('Choose an active credit item or keep the original archived item.')
                item_label = row['item_label']
            elif item_label is not None or not keep_item or row['item_label'] is not None:
                item_label = _validated_label(item_key, item_label)

            _check_detail_items((item_key,), **details)
            old_snapshots = tuple(row[column] for column in _DETAIL_COLUMNS)
            saved_periods = ()
            if keep_item and item_key == MENTOR_MONTHLY and old_snapshots[0] is not None:
                saved_periods, _, _ = _credit_details(old_snapshots)
                if mentee_rows is None and saved_periods:
                    start_date, end_date = _mentoring_dates(saved_periods)
            units, reason, start_date, end_date, snapshots = _application_values(
                item_key, requested_points, reason, start_date, end_date, manual_points=True, **details,
            )
            if keep_item and not any(snapshots):
                snapshots = old_snapshots
            elif saved_periods:
                periods, _, _ = _credit_details(snapshots)
                saved_by_dates = {(period.name, period.start_date, period.end_date): period for period in saved_periods}
                updated_periods = [
                    saved_by_dates.get((period.name, period.start_date, period.end_date), period) for period in periods
                ]
                snapshots = (_mentee_snapshot(updated_periods), *snapshots[1:])
            elif not keep_item:
                _require_item_details(item_key, any(snapshots))
            if start_date is None and (not keep_item or row['start_date'] is not None or row['end_date'] is not None):
                raise ValueError('Both activity dates are required.')

            if approved_points is not None:
                actual = _parse_coefficient(_coefficient_text(approved_points))
                coefficient = Fraction(actual) / Fraction(_from_fixed_units(units))
            coefficient_text = _coefficient_text(coefficient)
            if _parse_coefficient(coefficient_text) > 0:
                claim = _claim(item_key, reason, start_date, end_date, *_credit_details(snapshots))
                _check_credit_overlap(db, member_name, claim, include_pending=False, exclude_request_id=request_id)

            fingerprint = row['submission_fingerprint'] or _submission_fingerprint(_submission_values(row))
            # The leading dot cannot occur on an original token, and the ID is unique across members.
            token = row['request_token'] if member_name == row['member_name'] else f'.admin-edit.{request_id}'
            db.execute(f'''
                UPDATE credit_requests
                SET original_member_name = {_ORIGINAL_MEMBER}, original_item_key = {_ORIGINAL_ITEM},
                    original_request_token = {_ORIGINAL_TOKEN}, request_token = ?, member_name = ?,
                    item_key = ?, item_label = ?, requested_units = ?, reason = ?, start_date = ?, end_date = ?,
                    submitted_at = ?, coefficient_text = ?, reviewed_by = ?, reviewed_at = ?, review_reason = ?,
                    mentee_periods = ?, interview_names = ?, mentored_publication = ?, submission_fingerprint = ?,
                    admin_edited_by = ?, admin_edited_at = ?, revision = revision + 1
                WHERE id = ?
            ''', (token, member_name, item_key, item_label, units, reason, start_date, end_date, submitted_at.isoformat(),
                  coefficient_text, reviewed_by, reviewed_at.isoformat(), review_reason, *snapshots, fingerprint,
                  actor, _utc_timestamp(), request_id))
            edited = db.execute(f'SELECT {_REQUEST_COLUMNS} FROM credit_requests WHERE id = ?', (request_id,)).fetchone()
            return _credit_request(edited)

    def review(
        self, request_id, coefficient, reason='', reviewer_name=None, *, revision=None, amend: bool = False,
    ) -> CreditRequest | None:
        _validate_request_id(request_id)
        if amend or revision is not None:
            _validate_revision(revision)
        coefficient_text = _coefficient_text(coefficient)
        positive_credit = _parse_coefficient(coefficient_text) > 0
        reason = _review_reason(reason)
        reviewer_name = _required_text(reviewer_name, 'Reviewer name', 40)

        review_state = 'IS NOT NULL' if amend else 'IS NULL'
        eligible = f'''id = ? AND coefficient_text {review_state} AND deleted_at IS NULL
                       AND withdrawn_at IS NULL AND (? IS NULL OR revision = ?)'''
        identity = request_id, revision, revision
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(f'SELECT {_REQUEST_COLUMNS} FROM credit_requests WHERE {eligible}', identity).fetchone()
            if row is None:
                return None
            if amend and row['revision'] == _MAX_REQUEST_ID:
                raise ValueError('Request revision cannot be increased.')
            if positive_credit:
                request = _credit_request(row)
                _check_credit_overlap(db, request.member_name, _record_claim(request),
                                      include_pending=False, exclude_request_id=request_id)
            update = db.execute(f'''
                UPDATE credit_requests
                SET coefficient_text = ?, review_reason = ?, reviewed_by = ?, reviewed_at = ?, revision = revision + ?
                WHERE {eligible}
            ''', (coefficient_text, reason, reviewer_name, _utc_timestamp(), 1 if amend else 0, *identity))
            if not update.rowcount:
                return None
            row = db.execute(
                f'SELECT {_REQUEST_COLUMNS} FROM credit_requests WHERE id = ?', (request_id,)
            ).fetchone()
            return _credit_request(row)

    def delete(self, request_id, reviewer_name, *, own_withdrawn=False) -> bool:
        _validate_request_id(request_id)
        reviewer_name = _required_text(reviewer_name, 'Reviewer name', 40)

        with self._connect() as db:
            update = db.execute('''
                UPDATE credit_requests
                SET deleted_at = ?, deleted_by = ?
                WHERE id = ? AND deleted_at IS NULL
                      AND (NOT ? OR (member_name = ? AND withdrawn_at IS NOT NULL AND coefficient_text IS NULL))
            ''', (_utc_timestamp(), reviewer_name, request_id, own_withdrawn, reviewer_name))
            return update.rowcount == 1

    def approved_totals(self) -> dict[str, CreditPoints]:
        totals = {}
        with self._connect() as db:
            rows = db.execute('''
                SELECT member_name, requested_units, coefficient_text
                FROM credit_requests
                WHERE coefficient_text IS NOT NULL AND deleted_at IS NULL AND withdrawn_at IS NULL
                ORDER BY member_name
            ''')
            for name, member_rows in groupby(rows, key=lambda row: row['member_name']):
                totals[name] = sum_points(
                    _product_points(_from_fixed_units(row['requested_units']), _parse_coefficient(row['coefficient_text']))
                    for row in member_rows
                )
        return totals
