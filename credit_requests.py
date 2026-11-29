from calendar import monthrange
from collections.abc import Iterable, Mapping, Set
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Context, Decimal, localcontext
from itertools import groupby
import json
import re
import sqlite3

from credit_items import CREDIT_ITEMS_BY_KEY, MENTOR_MONTHLY, MENTORED_PAPER, RECRUITMENT_INTERVIEW


MAX_BATCH_ITEMS = len(CREDIT_ITEMS_BY_KEY)
MAX_MENTEES = 50
MAX_MENTEE_NAME_LENGTH = 60
MENTEE_FIELDS = ('mentee_name', 'mentee_start', 'mentee_end')
MAX_INTERVIEW_NAMES = 50
MAX_INTERVIEW_NAME_LENGTH = 60
INTERVIEW_NAME_FIELD = 'interview_name'
MENTORED_PUBLICATION_FIELDS = ('mentored_student', 'mentored_title', 'mentored_venue')
MENTORED_PUBLICATION_LENGTHS = (120, 300, 200)
_MENTEE_REQUIRED = '请为带教事项填写至少一位被带教同学及其带教日期。'
_INTERVIEW_REQUIRED = '请至少填写一位被面试同学的姓名。'
_MENTORED_PUBLICATION_REQUIRED = '请填写所带学生姓名、论文题目和发表期刊或会议。'
_MAX_COEFFICIENT_CHARS = 16 * 1024
COEFFICIENT_PATTERN = r'[+]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)'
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
_REQUEST_COLUMNS = (
    'id, member_name, requested_units, reason, submitted_at, '
    'coefficient_text, review_reason, reviewed_by, reviewed_at, item_key, item_label, '
    'start_date, end_date, ' + ', '.join(_DETAIL_COLUMNS)
)
_OPTIONAL_COLUMNS = (
    'item_key', 'item_label', 'batch_token', 'start_date', 'end_date',
    'deleted_at', 'deleted_by', *_DETAIL_COLUMNS,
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
        deleted_at TEXT,
        deleted_by TEXT CHECK ((deleted_at IS NULL) = (deleted_by IS NULL)),
        UNIQUE (member_name, request_token),
        CHECK (
            (coefficient_text IS NULL AND review_reason IS NULL AND reviewed_by IS NULL AND reviewed_at IS NULL)
            OR (coefficient_text IS NOT NULL AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)
        )
    )
'''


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


@dataclass(frozen=True)
class CreditRequest:
    id: int
    member_name: str
    requested_points: Decimal
    reason: str
    submitted_at: str
    coefficient: Decimal | None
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

    @property
    def approved_points(self) -> Decimal | None:
        if self.coefficient is None:
            return None
        return _product_points(self.requested_points, self.coefficient)


class ProjectParticipationOverlap(ValueError):
    """A member already has a project participation request in the same mode and date range."""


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
}


def _require_item_details(item_key, provided=False):
    if not provided and item_key in _REQUIRED_ITEM_DETAILS:
        error, message = _REQUIRED_ITEM_DETAILS[item_key]
        raise error(message)


def _check_project_overlap(db, member_name, item_key, start_date, end_date, *, include_pending=True):
    item = CREDIT_ITEMS_BY_KEY.get(item_key)
    if item is None or item.participation_mode is None or start_date is None or end_date is None:
        return
    overlapping = db.execute('''
        SELECT item_key, start_date, end_date, coefficient_text
        FROM credit_requests
        WHERE member_name = ? AND deleted_at IS NULL AND start_date <= ? AND end_date >= ?
        ORDER BY start_date, id
    ''', (member_name, end_date, start_date))
    for row in overlapping:
        other = CREDIT_ITEMS_BY_KEY.get(row['item_key'])
        if other is None or other.participation_mode != item.participation_mode:
            continue
        coefficient = row['coefficient_text']
        if (coefficient is None and include_pending) or (coefficient is not None and Decimal(coefficient) > 0):
            raise ProjectParticipationOverlap(
                f'服务日期与项目「{other.label}」重叠'
                f'（{row["start_date"]} 至 {row["end_date"]}）。同一时段每类项目参与积分最多计一项。'
            )


def _product_points(points, coefficient):
    precision = len(points.as_tuple().digits) + len(coefficient.as_tuple().digits)
    with localcontext(Context(prec=precision)):
        return points * coefficient


def sum_points(values: Iterable[Decimal]) -> Decimal:
    total = Decimal(0)
    for value in values:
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
    error = 'Coefficient must be a finite nonnegative plain decimal within the review form size limit.'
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


def _submission_values(requested_points, reason, item_key, item_label):
    units = _fixed_units(requested_points, 'Requested points', Decimal('0.0001'), _MAX_POINTS)
    reason = _required_text(reason, 'Request reason', 1000)
    if item_key is not None or item_label is not None:
        if not isinstance(item_key, str) or len(item_key) > 128 or not _ITEM_KEY.fullmatch(item_key):
            raise ValueError('Invalid credit item key.')
        item_label = _required_text(item_label, 'Credit item label', 300)
    return units, reason, item_label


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


def _complete_mentoring_months(start, end):
    # Use the exclusive end to count a period ending the day before an anniversary.
    if end == date.max:
        year, month, day = end.year + 1, 1, 1
    else:
        exclusive_end = end + timedelta(days=1)
        year, month, day = exclusive_end.year, exclusive_end.month, exclusive_end.day
    months = (year - start.year) * 12 + month - start.month
    return months - (day < min(start.day, monthrange(year, month)[1]))


def _mentee_periods(rows):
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
        periods.append(MenteePeriod(name, start_date, end_date, _complete_mentoring_months(start, end)))
    if not periods:
        raise MentoringCreditError(_MENTEE_REQUIRED)
    months = sum(period.months for period in periods)
    if not months:
        raise MentoringCreditError('所填带教时段均不足一个完整月，本次申请没有可计积分。')
    points = _from_fixed_units(months * _HALF_POINT_UNITS)
    if points > _MAX_POINTS:
        raise MentoringCreditError('本次带教申请的积分超出可提交范围。')
    return periods, points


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


def _mentored_publication(values):
    if not isinstance(values, (tuple, list)) or len(values) != len(MENTORED_PUBLICATION_FIELDS):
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
    return MentoredPublication(*normalized)


def _utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _credit_request(row):
    coefficient = row['coefficient_text']
    periods = row['mentee_periods']
    interview_names = row['interview_names']
    publication = row['mentored_publication']
    return CreditRequest(
        id=row['id'],
        member_name=row['member_name'],
        requested_points=_from_fixed_units(row['requested_units']),
        reason=row['reason'],
        submitted_at=row['submitted_at'],
        coefficient=None if coefficient is None else Decimal(coefficient),
        review_reason=row['review_reason'],
        reviewed_by=row['reviewed_by'],
        reviewed_at=row['reviewed_at'],
        item_key=row['item_key'],
        item_label=row['item_label'],
        start_date=row['start_date'],
        end_date=row['end_date'],
        mentee_periods=tuple(MenteePeriod(**period) for period in json.loads(periods)) if periods is not None else (),
        interview_names=tuple(json.loads(interview_names)) if interview_names is not None else (),
        mentored_publication=MentoredPublication(**json.loads(publication)) if publication is not None else None,
    )


def _migrate_coefficients(db, columns):
    db.execute(_TABLE_SCHEMA.format(table_name='credit_requests_migrated'))
    metadata = ', '.join(name if name in columns else 'NULL' for name in _OPTIONAL_COLUMNS)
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
                for column in _DETAIL_COLUMNS:
                    if column not in columns:
                        db.execute(f'ALTER TABLE credit_requests ADD COLUMN {column} TEXT')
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
            db.execute('''
                CREATE INDEX IF NOT EXISTS credit_requests_member_batch
                    ON credit_requests (member_name, batch_token)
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
        units, reason, item_label = _submission_values(requested_points, reason, item_key, item_label)
        start_date, end_date = _submission_dates(start_date, end_date)
        _validate_request_token(request_token)

        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute(
                'SELECT 1 FROM credit_requests WHERE member_name = ? AND batch_token = ? LIMIT 1',
                (member_name, request_token),
            ).fetchone():
                raise ValueError('Request token is already associated with a different submission.')
            query = (f'SELECT {_REQUEST_COLUMNS}, deleted_at FROM credit_requests '
                     'WHERE member_name = ? AND request_token = ?')
            row = db.execute(query, (member_name, request_token)).fetchone()
            if row is None:
                _require_item_details(item_key)
                if start_date is None:
                    raise ValueError('Both activity dates are required.')
                _check_project_overlap(db, member_name, item_key, start_date, end_date)
                db.execute('''
                    INSERT INTO credit_requests (
                        member_name, requested_units, reason, request_token, submitted_at,
                        item_key, item_label, start_date, end_date
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (member_name, units, reason, request_token, _utc_timestamp(),
                      item_key, item_label, start_date, end_date))
                row = db.execute(query, (member_name, request_token)).fetchone()
            previous = (row['requested_units'], row['reason'], row['item_key'], row['start_date'], row['end_date'])
            if previous != (units, reason, item_key, start_date, end_date):
                raise ValueError('Request token is already associated with a different submission.')
            if row['deleted_at'] is not None:
                raise ValueError('This credit request was deleted.')
            return _credit_request(row)

    def submit_batch(
        self, member_name, entries, request_token, *, mentee_rows=None, interview_names=None, mentored_publication=None,
    ) -> list[CreditRequest]:
        member_name = _required_text(member_name, 'Member name', 40)
        _validate_request_token(request_token)
        try:
            entries = iter(entries)
        except TypeError as error:
            raise ValueError('Credit entries must be iterable.') from error

        prepared = {}
        for entry in entries:
            if len(prepared) >= MAX_BATCH_ITEMS:
                raise ValueError(f'A credit submission may contain at most {MAX_BATCH_ITEMS} items.')
            if not isinstance(entry, (tuple, list)) or len(entry) not in (4, 6):
                raise ValueError('Each entry must contain a credit item, label, points, reason and activity dates.')
            item_key, item_label, requested_points, reason, *dates = entry
            if not isinstance(item_key, str):
                raise ValueError('Each entry must identify a credit item.')
            if item_key in prepared:
                raise ValueError('A credit item may only be submitted once per batch.')
            mentee_snapshot = interview_snapshot = publication_snapshot = None
            if item_key == MENTOR_MONTHLY and mentee_rows is not None:
                periods, requested_points = _mentee_periods(mentee_rows)
                start_date = min(period.start_date for period in periods)
                end_date = max(period.end_date for period in periods)
                mentee_snapshot = json.dumps([asdict(period) for period in periods], ensure_ascii=False, separators=(',', ':'))
            else:
                start_date, end_date = _submission_dates(*dates)
            if item_key == RECRUITMENT_INTERVIEW and interview_names is not None:
                names = _interview_names(interview_names)
                requested_points = _from_fixed_units(len(names) * _HALF_POINT_UNITS)
                interview_snapshot = json.dumps(names, ensure_ascii=False, separators=(',', ':'))
            if item_key == MENTORED_PAPER and mentored_publication is not None:
                publication = _mentored_publication(mentored_publication)
                publication_snapshot = json.dumps(asdict(publication), ensure_ascii=False, separators=(',', ':'))
            units, reason, item_label = _submission_values(requested_points, reason, item_key, item_label)
            snapshots = (mentee_snapshot, interview_snapshot, publication_snapshot)
            prepared[item_key] = (units, reason, item_label, start_date, end_date, snapshots)
        if not prepared:
            raise ValueError('Select at least one credit item.')
        if mentee_rows is not None and MENTOR_MONTHLY not in prepared:
            raise MentoringCreditError('请添加带教事项后再填写被带教同学的信息。')
        if interview_names is not None and RECRUITMENT_INTERVIEW not in prepared:
            raise InterviewCreditError('请添加面试事项后再填写被面试同学的姓名。')
        if mentored_publication is not None and MENTORED_PAPER not in prepared:
            raise MentoredPublicationError('请添加带教发表论文事项后再填写论文信息。')

        query = f'''
            SELECT {_REQUEST_COLUMNS}, deleted_at FROM credit_requests
            WHERE member_name = ? AND batch_token = ? ORDER BY id
        '''
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute(
                'SELECT 1 FROM credit_requests WHERE member_name = ? AND request_token = ?',
                (member_name, request_token),
            ).fetchone():
                raise ValueError('Request token is already associated with a different submission.')
            rows = db.execute(query, (member_name, request_token)).fetchall()
            if rows:
                previous = {
                    row['item_key']: (row['requested_units'], row['reason'], row['start_date'], row['end_date'],
                                      *(row[column] for column in _DETAIL_COLUMNS))
                    for row in rows
                }
                current = {
                    key: (units, reason, start_date, end_date, *snapshots)
                    for key, (units, reason, _, start_date, end_date, snapshots) in prepared.items()
                }
                if previous != current:
                    raise ValueError('Request token is already associated with a different submission.')
                return [_credit_request(row) for row in rows if row['deleted_at'] is None]

            submitted_at = _utc_timestamp()
            for item_key, (units, reason, label, start_date, end_date, snapshots) in prepared.items():
                _require_item_details(item_key, any(snapshots))
                if start_date is None:
                    raise ValueError('Both activity dates are required for each credit item.')
                _check_project_overlap(db, member_name, item_key, start_date, end_date)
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

    def all(self) -> list[CreditRequest]:
        with self._connect() as db:
            rows = db.execute(f'''
                SELECT {_REQUEST_COLUMNS} FROM credit_requests
                WHERE deleted_at IS NULL ORDER BY start_date DESC, id DESC
            ''')
            return [_credit_request(row) for row in rows]

    def review(self, request_id, coefficient, reason='', reviewer_name=None) -> CreditRequest | None:
        if type(request_id) is not int or not 1 <= request_id <= _MAX_REQUEST_ID:
            raise ValueError('Invalid request ID.')
        coefficient = _coefficient_text(coefficient)
        if isinstance(reason, str) and not reason.strip():
            reason = None
        elif reason is not None:
            reason = _required_text(reason, 'Review reason', 1000)
        reviewer_name = _required_text(reviewer_name, 'Reviewer name', 40)

        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            pending = db.execute('''
                SELECT member_name, item_key, start_date, end_date FROM credit_requests
                WHERE id = ? AND coefficient_text IS NULL AND deleted_at IS NULL
            ''', (request_id,)).fetchone()
            if pending is None:
                return None
            if Decimal(coefficient) > 0:
                _check_project_overlap(db, *pending, include_pending=False)
            update = db.execute('''
                UPDATE credit_requests
                SET coefficient_text = ?, review_reason = ?, reviewed_by = ?, reviewed_at = ?
                WHERE id = ? AND coefficient_text IS NULL AND deleted_at IS NULL
            ''', (coefficient, reason, reviewer_name, _utc_timestamp(), request_id))
            if not update.rowcount:
                return None
            row = db.execute(
                f'SELECT {_REQUEST_COLUMNS} FROM credit_requests WHERE id = ?', (request_id,)
            ).fetchone()
            return _credit_request(row)

    def delete(self, request_id, reviewer_name) -> bool:
        if type(request_id) is not int or not 1 <= request_id <= _MAX_REQUEST_ID:
            raise ValueError('Invalid request ID.')
        reviewer_name = _required_text(reviewer_name, 'Reviewer name', 40)

        with self._connect() as db:
            update = db.execute('''
                UPDATE credit_requests
                SET deleted_at = ?, deleted_by = ?
                WHERE id = ? AND deleted_at IS NULL
            ''', (_utc_timestamp(), reviewer_name, request_id))
            return update.rowcount == 1

    def approved_totals(self) -> dict[str, Decimal]:
        totals = {}
        with self._connect() as db:
            rows = db.execute('''
                SELECT member_name, requested_units, coefficient_text
                FROM credit_requests
                WHERE coefficient_text IS NOT NULL AND deleted_at IS NULL
                ORDER BY member_name
            ''')
            for name, member_rows in groupby(rows, key=lambda row: row['member_name']):
                totals[name] = sum_points(
                    _product_points(_from_fixed_units(row['requested_units']), Decimal(row['coefficient_text']))
                    for row in member_rows
                )
        return totals
