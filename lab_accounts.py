from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import scrypt, sha256
from hmac import compare_digest, digest
import re
import secrets
import sqlite3
from time import time


_USERNAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,39}')
_CARD = re.compile(r'[0-9]{1,24}')
_EMAIL = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_{|}~-]+@"
    r'(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+'
    r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
)
_RESET_TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
_RESET_SECONDS = 30 * 60
_RESET_COOLDOWN = 60
_USERNAME_MODE = 'username_login'
_INITIAL_DEFAULT_PASSWORD = '666666'
RESET_PASSWORD_MIN_LENGTH = 6
RESET_PASSWORD_MAX_LENGTH = 128
_DUMMY_SALT = bytes(16)
_DUMMY_HASH = bytes(32)
_STUDENT_AUTH_CONFIGURED = (
    'username IS NOT NULL AND email IS NOT NULL AND password_salt IS NOT NULL AND password_hash IS NOT NULL'
)


@dataclass(frozen=True)
class LoginIdentity:
    role: str
    name: str
    username: str
    email: str = field(repr=False)
    student_key: bytes | None = field(repr=False)
    admin_salt: bytes | None = field(repr=False)
    card_tail: str | None = field(repr=False)
    initial_default: bool


@dataclass(frozen=True, repr=False)
class _LoginCredential:
    role: str
    name: str
    username: str
    email: str
    student_key: bytes | None
    salt: bytes
    password_hash: bytes
    card_tail: str | None
    initial_default: bool


def _username(value):
    if not isinstance(value, str) or not _USERNAME.fullmatch(value.strip()):
        raise ValueError('Username must contain 1–40 permitted ASCII characters.')
    return value.strip().lower()


def _member_name(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 40 or '\x00' in value:
        raise ValueError('Display name must contain 1–40 characters.')
    return value.strip()


def _email(value):
    if not isinstance(value, str):
        raise ValueError('A valid bound email address is required.')
    value = value.strip()
    if not value or len(value) > 254 or not _EMAIL.fullmatch(value):
        raise ValueError('A valid bound email address is required.')
    local, _, _ = value.partition('@')
    if len(local) > 64 or local.startswith('.') or local.endswith('.') or '..' in local:
        raise ValueError('A valid bound email address is required.')
    return value


def valid_new_password(value, *, minimum=RESET_PASSWORD_MIN_LENGTH):
    return (isinstance(value, str) and minimum <= len(value) <= RESET_PASSWORD_MAX_LENGTH
            and bool(value.strip()) and '\x00' not in value and value != _INITIAL_DEFAULT_PASSWORD)


def _reset_hash(token):
    if not isinstance(token, str) or not _RESET_TOKEN.fullmatch(token):
        return None
    return sha256(token.encode('ascii')).digest()


def _ensure_columns(db, table, definitions):
    columns = {column[1] for column in db.execute(f'PRAGMA table_info({table})')}
    for name, definition in definitions:
        if name not in columns:
            db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')


class Accounts:
    def __init__(self, path):
        self.path = path
        with self.connect() as db:
            db.executescript('''
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS settings (
                    name TEXT PRIMARY KEY,
                    value BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS students (
                    account_key BLOB PRIMARY KEY,
                    name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                    source TEXT NOT NULL DEFAULT 'document' CHECK (source IN ('document', 'pending', 'manual'))
                );
                CREATE TABLE IF NOT EXISTS administrator (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    name TEXT NOT NULL,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS password_resets (
                    username TEXT PRIMARY KEY COLLATE NOCASE,
                    token_hash BLOB UNIQUE,
                    requested_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                );
            ''')
            _ensure_columns(db, 'students', (
                ('source', "TEXT NOT NULL DEFAULT 'document' CHECK (source IN ('document', 'pending', 'manual'))"),
                ('username', 'TEXT COLLATE NOCASE'),
                ('email', 'TEXT'),
                ('password_salt', 'BLOB'),
                ('password_hash', 'BLOB'),
                ('card_tail', 'TEXT'),
                ('initial_default', 'INTEGER NOT NULL DEFAULT 0 CHECK (initial_default IN (0, 1))'),
            ))
            _ensure_columns(db, 'administrator', (('username', 'TEXT COLLATE NOCASE'), ('email', 'TEXT')))
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS students_username ON students(username) WHERE username IS NOT NULL')
            db.execute("INSERT OR IGNORE INTO settings (name, value) VALUES ('member_key', ?)", (secrets.token_bytes(32),))
            self.member_key = db.execute("SELECT value FROM settings WHERE name = 'member_key'").fetchone()[0]

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    @staticmethod
    def _uses_usernames(db):
        row = db.execute('SELECT value FROM settings WHERE name = ?', (_USERNAME_MODE,)).fetchone()
        return bool(row and row[0] == b'1')

    def uses_usernames(self) -> bool:
        with self.connect() as db:
            return self._uses_usernames(db)

    def student_key(self, name, card_number):
        return digest(self.member_key, (name + '\0' + card_number).encode('utf-8'), 'sha256')

    def sync_roster(self, roster, documents=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if documents is not None:
                db.execute(
                    "INSERT INTO settings (name, value) VALUES ('documents', ?) "
                    'ON CONFLICT(name) DO UPDATE SET value = excluded.value',
                    (documents,),
                )
            if self._uses_usernames(db):
                return
            existing = {
                name: (key, enabled, source)
                for key, name, enabled, source in db.execute('SELECT account_key, name, enabled, source FROM students')
            }
            students = []
            for name, number in roster.items():
                key, enabled, source = existing.get(name, (None, 0, 'pending'))
                if number is not None:
                    active = 1 if source == 'pending' else enabled
                    students.append((self.student_key(name, number), name, active, 'document'))
                elif source == 'manual':
                    students.append((key, name, enabled, 'manual'))
                else:
                    pending_key = digest(self.member_key, ('pending\0' + name).encode('utf-8'), 'sha256')
                    students.append((pending_key, name, 0, 'pending'))
            db.executemany('''
                INSERT OR IGNORE INTO students (account_key, name, enabled, source) VALUES (?, ?, ?, ?)
            ''', students)
            db.executemany('UPDATE students SET source = ? WHERE account_key = ?', [(source, key) for key, _, _, source in students])
            live_keys = {key for key, _, _, _ in students}
            obsolete = [(key,) for (key,) in db.execute('SELECT account_key FROM students') if key not in live_keys]
            db.executemany('DELETE FROM students WHERE account_key = ?', obsolete)

    def documents(self):
        with self.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE name = 'documents'").fetchone()
            return row[0] if row else None

    def student_enabled(self, account_key):
        with self.connect() as db:
            result = db.execute('SELECT enabled FROM students WHERE account_key = ?', (account_key,)).fetchone()
        return bool(result and result[0])

    def students(self):
        with self.connect() as db:
            return db.execute('SELECT account_key, name, enabled, source FROM students ORDER BY name').fetchall()

    def student_login_details(self) -> dict[bytes, tuple[str, str]]:
        with self.connect() as db:
            return {
                key: (username, email)
                for key, username, email in db.execute(
                    f'SELECT account_key, username, email FROM students WHERE {_STUDENT_AUTH_CONFIGURED}'
                )
            }

    def recovery_contact(self, session) -> tuple[str, str] | None:
        if session is None:
            return None
        with self.connect() as db:
            if session.role == 'student':
                return db.execute(f'''
                    SELECT username, email FROM students
                    WHERE account_key = ? AND enabled = 1 AND {_STUDENT_AUTH_CONFIGURED}
                ''', (session.student_key,)).fetchone()
            if session.role == 'admin':
                return db.execute('''
                    SELECT username, email FROM administrator
                    WHERE id = 1 AND name = ? AND username IS NOT NULL AND email IS NOT NULL
                ''', (session.name,)).fetchone()
        return None

    def change_student_access(self, account_key, enabled):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            modern = self._uses_usernames(db)
            condition = _STUDENT_AUTH_CONFIGURED if modern else "source != 'pending'"
            changed = db.execute(
                f'UPDATE students SET enabled = ? WHERE account_key = ? AND {condition}', (enabled, account_key)
            ).rowcount == 1
            if changed and modern:
                db.execute('''
                    UPDATE password_resets SET token_hash = NULL
                    WHERE username = (SELECT username FROM students WHERE account_key = ? AND enabled = 0)
                ''', (account_key,))
            return changed

    def fill_student_card(self, account_key, card_number):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._uses_usernames(db):
                return False
            row = db.execute("SELECT name FROM students WHERE account_key = ? AND source IN ('pending', 'manual')", (account_key,)).fetchone()
            if not row:
                return False
            key = self.student_key(row[0], card_number)
            return db.execute("UPDATE students SET account_key = ?, enabled = CASE WHEN source = 'pending' THEN 1 ELSE enabled END, "
                              "source = 'manual' WHERE account_key = ?",
                              (key, account_key)).rowcount == 1

    @staticmethod
    def password_hash(password, salt):
        return scrypt(password.encode('utf-8'), salt=salt, n=2**16, r=8, p=1, maxmem=96 * 1024 * 1024, dklen=32)

    def set_admin(self, name, password):
        salt = secrets.token_bytes(16)
        password_hash = self.password_hash(password, salt)
        with self.connect() as db:
            db.execute('''
                INSERT INTO administrator (id, name, salt, password_hash) VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name, salt = excluded.salt, password_hash = excluded.password_hash
            ''', (name, salt, password_hash))
            db.execute('''
                UPDATE password_resets SET token_hash = NULL
                WHERE username = (SELECT username FROM administrator WHERE id = 1)
            ''')

    def verify_admin(self, name, password):
        return self.verify_admin_salt(name, password) is not None

    def verify_admin_salt(self, name, password):
        with self.connect() as db:
            account = db.execute('SELECT name, salt, password_hash FROM administrator WHERE id = 1').fetchone()
        if account is None or account[0] != name:
            return None
        _, salt, stored_hash = account
        return salt if compare_digest(self.password_hash(password, salt), stored_hash) else None

    @staticmethod
    def _login_credential(db, username):
        row = db.execute(f'''
            SELECT 'student', name, username, email, account_key,
                   password_salt, password_hash, card_tail, initial_default
            FROM students WHERE username = ? AND enabled = 1 AND {_STUDENT_AUTH_CONFIGURED}
            UNION ALL
            SELECT 'admin', name, username, email, NULL, salt, password_hash, NULL, 0
            FROM administrator WHERE username = ? AND id = 1 AND email IS NOT NULL
        ''', (username, username)).fetchone()
        return _LoginCredential(*row) if row is not None else None

    def verify_login(self, username, password) -> LoginIdentity | None:
        if not isinstance(password, str) or not 0 < len(password) <= 128 or '\x00' in password:
            return None
        try:
            username = _username(username)
        except ValueError:
            username = None
        with self.connect() as db:
            if not self._uses_usernames(db):
                return None
            account = self._login_credential(db, username)
        salt = account.salt if account else _DUMMY_SALT
        expected = account.password_hash if account else _DUMMY_HASH
        if not compare_digest(self.password_hash(password, salt), expected) or account is None:
            return None
        return LoginIdentity(
            account.role, account.name, account.username, account.email, account.student_key,
            account.salt if account.role == 'admin' else None, account.card_tail, bool(account.initial_default),
        )

    def replace_login_roster(self, members, admin):
        admin_name = _member_name(admin.get('name'))
        admin_username = _username(admin.get('username'))
        admin_email = _email(admin.get('email'))
        admin_password = admin.get('password')
        if not valid_new_password(admin_password, minimum=8):
            raise ValueError('Initial administrator password must contain 8–128 characters.')

        names, usernames = {admin_name}, {admin_username}
        clean_members = []
        for member in members:
            name = _member_name(member.get('name'))
            username = _username(member.get('username'))
            email = _email(member.get('email'))
            card = member.get('card')
            if card is not None and (not isinstance(card, str) or not _CARD.fullmatch(card.strip())):
                raise ValueError('Card number must contain 1–24 ASCII digits or be absent.')
            if name in names or username in usernames:
                raise ValueError('Duplicate display name or username in login roster.')
            names.add(name)
            usernames.add(username)
            clean_members.append((name, username, email, card.strip() if card is not None else None))

        student_rows = []
        for name, username, email, card in clean_members:
            password = card if card is not None else _INITIAL_DEFAULT_PASSWORD
            salt = secrets.token_bytes(16)
            student_rows.append((
                secrets.token_bytes(32), name, 1, 'manual', username, email, salt,
                self.password_hash(password, salt), card[-2:] if card is not None and len(card) >= 7 else None,
                int(password == _INITIAL_DEFAULT_PASSWORD),
            ))
        admin_salt = secrets.token_bytes(16)
        admin_hash = self.password_hash(admin_password, admin_salt)

        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'lab_sessions'").fetchone():
                db.execute('DELETE FROM lab_sessions')
            db.execute('DELETE FROM password_resets')
            db.execute('DELETE FROM students')
            db.execute('DELETE FROM administrator')
            db.executemany('''
                INSERT INTO students (
                    account_key, name, enabled, source, username, email,
                    password_salt, password_hash, card_tail, initial_default
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', student_rows)
            db.execute('''
                INSERT INTO administrator (id, name, salt, password_hash, username, email)
                VALUES (1, ?, ?, ?, ?, ?)
            ''', (admin_name, admin_salt, admin_hash, admin_username, admin_email))
            db.execute(
                'INSERT INTO settings (name, value) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value',
                (_USERNAME_MODE, b'1'),
            )

    def request_password_reset(self, username, email) -> tuple[str, str] | None:
        try:
            username, email = _username(username), _email(email)
        except ValueError:
            return None
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._uses_usernames(db):
                return None
            account = self._login_credential(db, username)
            if account is None or account.email.lower() != email.lower():
                return None
            now = int(time())
            previous = db.execute('SELECT requested_at FROM password_resets WHERE username = ?', (username,)).fetchone()
            if previous and previous[0] + _RESET_COOLDOWN > now:
                return None
            token = secrets.token_urlsafe(32)
            db.execute('''
                INSERT INTO password_resets (username, token_hash, requested_at, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    token_hash = excluded.token_hash,
                    requested_at = excluded.requested_at,
                    expires_at = excluded.expires_at
            ''', (username, _reset_hash(token), now, now + _RESET_SECONDS))
            return account.email, token

    def cancel_password_reset(self, raw_token) -> bool:
        hashed = _reset_hash(raw_token)
        if hashed is None:
            return False
        with self.connect() as db:
            return db.execute(
                'UPDATE password_resets SET token_hash = NULL WHERE token_hash = ?', (hashed,)
            ).rowcount == 1

    def _password_reset_credential(self, db, hashed):
        if not self._uses_usernames(db):
            return None
        row = db.execute(
            'SELECT username FROM password_resets WHERE token_hash = ? AND expires_at > ?',
            (hashed, int(time())),
        ).fetchone()
        return self._login_credential(db, row[0]) if row is not None else None

    def reset_token_valid(self, raw_token) -> bool:
        hashed = _reset_hash(raw_token)
        if hashed is None:
            return False
        with self.connect() as db:
            return self._password_reset_credential(db, hashed) is not None

    def reset_password(self, raw_token, new_password) -> bool:
        hashed = _reset_hash(raw_token)
        if hashed is None or not valid_new_password(new_password) or not self.reset_token_valid(raw_token):
            return False
        salt = secrets.token_bytes(16)
        password_hash = self.password_hash(new_password, salt)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            account = self._password_reset_credential(db, hashed)
            if account is None:
                return False
            if account.role == 'student':
                db.execute('''
                    UPDATE students
                    SET account_key = ?, password_salt = ?, password_hash = ?, initial_default = 0
                    WHERE account_key = ?
                ''', (secrets.token_bytes(32), salt, password_hash, account.student_key))
            else:
                db.execute('UPDATE administrator SET salt = ?, password_hash = ? WHERE id = 1', (salt, password_hash))
            db.execute('UPDATE password_resets SET token_hash = NULL WHERE token_hash = ?', (hashed,))
            return True
