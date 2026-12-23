import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from getpass import getpass
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
import json
import logging
from pathlib import Path
import re
import secrets
from threading import Lock
from time import monotonic, time
from urllib.parse import parse_qs, urlencode, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, make_server

from build_lab_site import SOURCES, document_fragment
from credit_items import CREDIT_ITEMS_BY_KEY, MENTORED_PAPER, MENTORED_PAPER_KEYS, MENTOR_MONTHLY, RECRUITMENT_INTERVIEW
from credit_pages import (
    BEIJING, admin_content, admin_history, admin_review_edit_content, editable_credit_item, member_content,
    member_edit_content, member_history, paper_input_columns,
)
from credit_progress import member_progress, render_progress
from credit_requests import (
    INTERVIEW_NAME_FIELD, MAX_BATCH_ITEMS, MAX_INTERVIEW_NAMES, MAX_MENTEES, MAX_MENTORED_PUBLICATIONS, MENTEE_FIELDS,
    MENTORED_PUBLICATION_FIELDS, CreditOverlapError, CreditRequests, InterviewCreditError, MentoredPublicationError,
    MentoringCreditError, MonthlyDurationError,
)
from lab_accounts import Accounts, RESET_PASSWORD_MAX_LENGTH, RESET_PASSWORD_MIN_LENGTH, valid_new_password
from lab_mail import MailConfigurationError, MailDeliveryError, load_mail_sender
from lab_sessions import SessionStore


ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = ROOT / '.lab-data'
COOKIE = 'lab_preview_session'
SESSION_SECONDS = 7 * 24 * 60 * 60
LOGIN_PAGE = '/#login'
MAX_FORM_BYTES = 16 * 1024
MAX_CREDIT_FORM_BYTES = 512 * 1024
PAPER_FIELDS_BY_ITEM = {key: tuple(name for name, _, _ in paper_input_columns(key)) for key in MENTORED_PAPER_KEYS}
PAPER_REPEATED_FIELDS = tuple(name for columns in PAPER_FIELDS_BY_ITEM.values() for name in columns)
CREDIT_REPEATED_FIELDS = (*MENTEE_FIELDS, INTERVIEW_NAME_FIELD, *PAPER_REPEATED_FIELDS)
MAX_CREDIT_FORM_FIELDS = (4 * MAX_BATCH_ITEMS + 1 + len(MENTEE_FIELDS) * MAX_MENTEES
                          + MAX_INTERVIEW_NAMES + len(MENTORED_PUBLICATION_FIELDS)
                          + len(PAPER_REPEATED_FIELDS) * MAX_MENTORED_PUBLICATIONS)
CREDIT_FORM_ERRORS = (
    CreditOverlapError, MonthlyDurationError, MentoringCreditError, InterviewCreditError, MentoredPublicationError,
)
CREDIT_FORM_NOTICE = '请填写申请理由和有效起止日期。需手填积分的事项请填写正数（最多四位小数）。'
LOGGER = logging.getLogger(__name__)
TEAM_NAME = 'Secure & Trustworthy Agents (STAGE)'
TEAM_NAME_HTML = '<strong>S</strong>ecure &amp; <strong>T</strong>rustworthy <strong>Age</strong>nts (STAGE)'
LOGOUT_FORM = ('<form method="post" action="/logout">'
               '<button class="logout-button" type="submit">退出登录</button>'
               '</form>').encode('utf-8')
ADMIN_LINK = '<a class="logout-button admin-link" href="/admin">管理账号</a>'.encode('utf-8')
CHANGE_PASSWORD_LINK = '<a class="logout-button admin-link" href="/forgot-password">修改密码</a>'
REVIEW_LINK = '<a class="logout-button admin-link" href="/admin/credits">审核积分</a>'
HISTORY_LINK = '<a class="logout-button admin-link" href="/credits/history">积分记录</a>'


def credit_form_entry(key, fields, *, editing=False, admin=False):
    point, reason, start, end = (f'{field}.{key}' for field in ('points', 'reason', 'start', 'end'))
    expected = {point, reason, start, end}
    details = {}
    item = CREDIT_ITEMS_BY_KEY.get(key)
    if item is not None and item.points_per_month is not None:
        if point not in fields and not admin:
            expected.remove(point)
    elif key == MENTOR_MONTHLY and (editing or fields.keys() & MENTEE_FIELDS or point not in fields):
        columns = [fields.get(name, ()) for name in MENTEE_FIELDS]
        if not columns[0] or len({len(column) for column in columns}) != 1:
            raise MentoringCreditError('请为每位带教对象填写姓名、开始日期和结束日期。')
        expected = {reason, *MENTEE_FIELDS}
        if admin:
            expected.add(point)
        details['mentee_rows'] = list(zip(*columns))
    elif key == RECRUITMENT_INTERVIEW and (editing or INTERVIEW_NAME_FIELD in fields or point not in fields):
        names = fields.get(INTERVIEW_NAME_FIELD, ())
        if not names:
            raise InterviewCreditError('请填写至少一位面试学生的姓名。')
        if not admin:
            expected.remove(point)
        expected.add(INTERVIEW_NAME_FIELD)
        details['interview_names'] = names
    elif key in PAPER_FIELDS_BY_ITEM:
        names = PAPER_FIELDS_BY_ITEM[key]
        if fields.keys() & names:
            columns = [fields.get(name, ()) for name in names]
            if not columns[0] or len({len(column) for column in columns}) != 1:
                raise MentoredPublicationError('请逐篇填写所有必填的论文信息。')
            expected.update(names)
            details['mentored_publications'] = {key: list(zip(*columns))}
        elif key == MENTORED_PAPER and fields.keys() & MENTORED_PUBLICATION_FIELDS:
            if any(field not in fields for field in MENTORED_PUBLICATION_FIELDS):
                raise MentoredPublicationError('请填写被带教学生姓名、论文标题和会议或期刊。')
            expected.update(MENTORED_PUBLICATION_FIELDS)
            details['mentored_publication'] = tuple(fields[field] for field in MENTORED_PUBLICATION_FIELDS)
        elif editing:
            raise MentoredPublicationError('请填写至少一篇带教论文的信息。')
    values = (fields.get(point, ''), fields.get(reason, ''), fields.get(start), fields.get(end))
    return expected, values, details


def credit_record_number(value):
    if re.fullmatch(r'[0-9]{1,19}', value):
        number = int(value)
        if number < 2**63:
            return number
    return None


def credit_query_id(query):
    name, _, value = query.partition('=')
    return credit_record_number(value) if name == 'id' else None


def credit_edit_timestamp(value):
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?', value):
        raise ValueError('Invalid local timestamp.')
    return datetime.fromisoformat(value).replace(tzinfo=BEIJING).isoformat(timespec='seconds')


def replace_login_section(site, section):
    start = site.index(b'<!-- LAB_LOGIN_START -->')
    end_marker = b'<!-- LAB_LOGIN_END -->'
    end = site.index(end_marker, start) + len(end_marker)
    return site[:start] + section + site[end:]


def editable_documents(data_dir):
    directory = data_dir / '课题组管理'
    articles = []
    try:
        for source in SOURCES.values():
            path = directory / Path(source['file']).with_suffix('.html')
            article = path.read_text(encoding='utf-8-sig').strip()
            if not re.fullmatch(r'<article(?:\s[^>]*)?>.*</article\s*>', article, re.IGNORECASE | re.DOTALL):
                return None
            articles.append(article)
    except (OSError, UnicodeError):
        return None
    return document_fragment(articles).encode('utf-8')


def load_card_watermarks(data_dir):
    if data_dir is None:
        return {}
    try:
        cards = json.loads((data_dir / 'member-card-watermarks.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        LOGGER.warning('Private member watermark data could not be read.')
        return {}
    if not isinstance(cards, dict):
        LOGGER.warning('Private member watermark data has an invalid format.')
        return {}
    return {name: card for name, card in cards.items()
            if 0 < len(name) <= 40 and isinstance(card, str) and re.fullmatch(r'[0-9]{1,24}', card)}


def watermark_layer(watermark):
    if not watermark:
        return b''
    labels = f'<span>{escape(watermark)}</span>' * 30
    return f'<div class="member-watermark" aria-hidden="true">{labels}</div>\n'.encode('utf-8')


def rename_frontier_direction(match):
    row = match.group()
    if '重要前沿方向'.encode('utf-8') not in row:
        return row
    return row.replace(b'Agentic Robots', b'Robot-Use Agents (RUA)', 1)


def authenticated_homepage(site, documents, role, watermark=None, credit_progress=b'', *, username_login=False,
                           service_duties=b''):
    site = replace_login_section(site, b'')
    controls = ADMIN_LINK + LOGOUT_FORM if role == 'admin' else LOGOUT_FORM
    if username_login:
        controls = CHANGE_PASSWORD_LINK.encode('utf-8') + controls
    resources_link = '<a class="lab-nav-link" href="#lab-resources">组内资料</a>'
    credit_url, credit_label = ('/admin/credits', '审核积分') if role == 'admin' else ('/credits', '新增积分')
    if credit_progress:
        progress_label = '我的积分进度' if role == 'student' else '积分进度'
        resources_link += f'\n        <a href="#service-credit-progress">{progress_label}</a>'
        action = f'<a class="logout-button admin-link credit-primary" href="{credit_url}">{credit_label}</a>'
        if role == 'student':
            action += f' {HISTORY_LINK}'
        actions = f'<p class="credit-actions">{action}</p>'.encode('utf-8')
        credit_progress = credit_progress.replace(b'</header>', actions + b'</header>', 1)
    resources_link += f'\n        <a href="{credit_url}">{credit_label}</a>'
    if role == 'student':
        resources_link += '\n        <a href="/credits/history">积分记录</a>'
    overrides = (
        ('<!-- LAB_HEAD -->', '<meta name="robots" content="noindex, nofollow">\n  <script src="search.js" defer></script>'),
        ('<a class="lab-nav-link" href="#login">组内登录</a>', resources_link),
        ('</title>', ' · 组内资料</title>'),
        ('<template id="lab-resources">', '<div id="lab-resources">'),
        ('</template><!-- LAB_RESOURCES_END -->', '</div>'),
    )
    for placeholder, content in overrides:
        site = site.replace(placeholder.encode('utf-8'), content.encode('utf-8'), 1)
    site = site.replace(b'<!-- AUTH_FORM -->', b'<div class="account-controls">' + controls + b'</div>', 1)
    site = site.replace(b'</body>', watermark_layer(watermark) + b'</body>', 1)
    team_name = f'<span class="team-name" lang="en">{TEAM_NAME_HTML}</span>'.encode('utf-8')
    former_name = '冯磊课题组'.encode('utf-8')
    documents = re.sub(rb'(?:SEU-PALM )?' + former_name, team_name, documents)
    documents = re.sub(rb'<tr\b[^>]*>.*?</tr>', rename_frontier_direction, documents, flags=re.I | re.S)
    return site.replace(b'<!-- LAB_DOCUMENTS -->', service_duties + credit_progress + documents, 1)


def login_section(notice, *, username_login=False):
    label = '账号' if username_login else '姓名'
    instructions = ('组员使用姓名拼音账号和密码登录。' if username_login
                    else '组员使用登记的姓名和一卡通号，管理员使用姓名和管理密码。')
    recovery = '<a href="/forgot-password">忘记密码？</a>' if username_login else ''
    return f'''<section class="login-section login-section-active wrap" id="login" aria-labelledby="login-title">
    <div class="login-context">
      <h2 id="login-title">组内登录</h2>
      <p>{instructions}</p>
    </div>
    <form method="post" action="/login" class="login-form">
      <label for="name">{label}</label>
      <input id="name" name="name" autocomplete="username" autocapitalize="none" maxlength="40" required>
      <label for="credential">密码</label>
      <input id="credential" name="credential" type="password" autocomplete="current-password" maxlength="128" required>
      <button type="submit">登录</button>
      {recovery}
      <p class="login-notice" role="status">{escape(notice)}</p>
    </form>
  </section>'''.encode('utf-8')


def password_page(title, notice, form='', *, signed_in=False):
    message = f'<p class="credit-notice" role="status">{escape(notice)}</p>' if notice else ''
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex, nofollow">
  <title>{escape(title)} · {escape(TEAM_NAME)}</title>
  <link rel="stylesheet" href="/site.css" referrerpolicy="no-referrer">
</head>
<body>
  <header class="site-header">
    <div class="wrap header-inner">
      <a href="/" rel="noreferrer" class="brand"><span class="brand-mark" aria-hidden="true"></span><span class="brand-name team-name" lang="en">{TEAM_NAME_HTML}</span></a>
    </div>
  </header>
  <main class="wrap document admin-panel">
    <header class="document-head"><h1>{escape(title)}</h1></header>
    <div class="document-body">
      {message}
      {form}
      <p><a href="{'/' if signed_in else LOGIN_PAGE}" rel="noreferrer">{'返回组内首页' if signed_in else '返回登录'}</a></p>
    </div>
  </main>
</body>
</html>'''.encode('utf-8')


def admin_page(students, login_details=None):
    rows = []
    modern = login_details is not None
    for key, name, enabled, source in students:
        safe_name = escape(name)
        controls = []
        if not modern and source in {'pending', 'manual'}:
            card_action = '补填' if source == 'pending' else '更换'
            controls.append(f'''<form class="admin-card-form" action="/admin/students" method="post">
              <input type="hidden" name="account" value="{key.hex()}">
              <input type="password" name="card" aria-label="{card_action}{safe_name}的一卡通号" placeholder="一卡通号" inputmode="numeric" autocomplete="off" pattern="[0-9]+" maxlength="24" required>
              <button class="logout-button" type="submit">{card_action}</button>
            </form>''')
        if not modern and source == 'pending':
            state = '待补充一卡通号'
        else:
            state = '已启用' if enabled else '已停用'
            action = '停用' if enabled else '启用'
            controls.append(f'''<form action="/admin/students" method="post">
              <input type="hidden" name="account" value="{key.hex()}">
              <button class="logout-button" type="submit" name="enabled" value="{int(not enabled)}" aria-label="{action}{safe_name}的账号">{action}</button>
            </form>''')
        extra = ''
        if modern:
            username, email = login_details.get(key, ('', ''))
            extra = f'<td>{escape(username)}</td><td>{escape(email)}</td>'
        rows.append(f'<tr><th scope="row">{safe_name}</th>{extra}<td>{state}</td><td>{"".join(controls)}</td></tr>')
    active_count = sum(enabled for _, _, enabled, _ in students)
    pending_count = sum(source == 'pending' for _, _, _, source in students)
    summary = f'已登记 {len(students)} 位组员，{active_count} 位已启用'
    if not modern:
        summary += f'，{pending_count} 位待补充一卡通号'
    extra_headers = '<th scope="col">账号</th><th scope="col">绑定邮箱</th>' if modern else ''
    change_password = CHANGE_PASSWORD_LINK if modern else ''
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>组员账号管理 · {escape(TEAM_NAME)}</title>
  <link rel="stylesheet" href="/site.css">
</head>
<body>
  <header class="site-header">
    <div class="wrap header-inner">
      <a href="/" class="brand"><span class="brand-mark" aria-hidden="true"></span><span class="brand-name team-name" lang="en">{TEAM_NAME_HTML}</span></a>
      <div class="account-controls">{REVIEW_LINK}{change_password}{LOGOUT_FORM.decode('utf-8')}</div>
    </div>
  </header>
  <main class="wrap document admin-panel">
    <header class="document-head">
      <h1>组员账号管理</h1>
      <p class="document-summary">{summary}。</p>
    </header>
    <div class="table-wrap" tabindex="0" role="region" aria-label="组员账号">
      <table aria-label="组员账号">
        <thead><tr><th scope="col">姓名</th>{extra_headers}<th scope="col">登录状态</th><th scope="col">操作</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
  </main>
</body>
</html>'''.encode('utf-8')


def credit_page(title, content, notice, watermark=None):
    message = f'<p class="credit-notice" role="status">{escape(notice)}</p>' if notice else ''
    progress_label = '我的积分进度' if watermark else '组内积分进度'
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex, nofollow">
  <title>{escape(title)} · {escape(TEAM_NAME)}</title>
  <link rel="stylesheet" href="/site.css">
</head>
<body>
  <header class="site-header">
    <div class="wrap header-inner">
      <a href="/" class="brand"><span class="brand-mark" aria-hidden="true"></span><span class="brand-name team-name" lang="en">{TEAM_NAME_HTML}</span></a>
      <div class="account-controls">
        <a class="logout-button admin-link" href="/#service-credit-progress">{progress_label}</a>
        {LOGOUT_FORM.decode('utf-8')}
      </div>
    </div>
  </header>
  <main class="wrap document admin-panel credit-panel">
    <header class="document-head"><h1>{escape(title)}</h1></header>
    <div class="document-body">
      {message}
      {content}
    </div>
  </main>
  {watermark_layer(watermark).decode('utf-8')}
</body>
</html>'''.encode('utf-8')


class LabSite:
    def __init__(self, accounts, documents, origin, credit_progress=b'', *, data_dir=None):
        self.accounts = accounts
        self.documents = documents
        self.data_dir = data_dir
        self.credit_progress = credit_progress
        self.credit_requests = CreditRequests(accounts.path)
        self.origin = origin
        self.host = urlsplit(origin).netloc
        self.secure = origin.startswith('https://')
        self.session_store = SessionStore(accounts.path)
        self.session_store.enable_account_revocation()
        self.attempts = {}
        self.purge_attempts_at = 0
        self.state_lock = Lock()
        self.card_watermarks = load_card_watermarks(data_dir)
        self.mail_sender = None
        self.mail_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='password-mail')
        if data_dir is not None:
            try:
                self.mail_sender = load_mail_sender(data_dir)
            except MailConfigurationError:
                LOGGER.error('Password recovery mail configuration is invalid.')

    def __call__(self, environ, start_response):
        status, content, headers = self.dispatch(environ)
        headers.append(('Content-Length', str(len(content))))
        if self.secure:
            headers.append(('Strict-Transport-Security', 'max-age=31536000'))
        start_response(f'{status.value} {status.phrase}', headers)
        return [b'' if environ['REQUEST_METHOD'] == 'HEAD' else content]

    def answer(self, status, content=b'', content_type='text/html', redirect=None, cookie=None, extra=()):
        headers = [
            ('Content-Type', f'{content_type}; charset=utf-8'),
            ('Cache-Control', 'no-store'),
            ('X-Content-Type-Options', 'nosniff'),
            ('Referrer-Policy', 'same-origin'),
            ('Content-Security-Policy', "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"),
            *extra,
        ]
        if redirect:
            headers.append(('Location', redirect))
        if cookie is not None:
            max_age = SESSION_SECONDS if cookie else 0
            secure = '; Secure' if self.secure else ''
            headers.append(('Set-Cookie', f'{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}'))
        return status, content, headers

    @staticmethod
    def token(environ):
        jar = SimpleCookie()
        try:
            jar.load(environ.get('HTTP_COOKIE', ''))
        except CookieError:
            return ''
        return jar[COOKIE].value if COOKIE in jar else ''

    def current_session(self, environ):
        token = self.token(environ)
        with self.state_lock:
            session = self.session_store.get(token)
            if session and session.role == 'student':
                if not self.accounts.student_enabled(session.student_key):
                    self.session_store.delete(token)
                    return None
                if card := self.card_watermarks.get(session.name):
                    session = replace(session, watermark=f'{session.name} · 一卡通号 {card}')
            return session

    def homepage(self, session=None, status=HTTPStatus.OK, notice='', extra=()):
        site = (ROOT / 'index.html').read_bytes()
        username_login = self.accounts.uses_usernames()
        if session:
            documents = editable_documents(self.data_dir) if self.data_dir is not None else None
            duties = b''
            if self.data_dir is not None:
                try:
                    duties = (self.data_dir / '课题组管理' / '组内事务分工.html').read_bytes()
                except FileNotFoundError:
                    pass
            site = authenticated_homepage(
                site, documents or self.documents, session.role, session.watermark, self.current_progress(session),
                username_login=username_login, service_duties=duties,
            )
        else:
            site = replace_login_section(site, login_section(notice, username_login=username_login))
        return self.answer(status, site, extra=extra)

    def current_progress(self, session):
        progress = self.credit_progress
        if self.data_dir is not None:
            try:
                progress = (self.data_dir / 'service-credit-progress.html').read_bytes()
            except OSError:
                pass
        if not progress:
            return b''
        totals = self.credit_requests.approved_totals()
        if session.role == 'student':
            return member_progress(progress, session.name, totals.get(session.name, Decimal(0)))
        if session.role == 'admin':
            return render_progress(progress, totals)
        return b''

    def dispatch(self, environ):
        if environ.get('HTTP_HOST', '').lower() != self.host or (self.secure and environ['wsgi.url_scheme'] != 'https'):
            return self.answer(HTTPStatus.BAD_REQUEST)
        method = environ['REQUEST_METHOD']
        if method in {'GET', 'HEAD'}:
            return self.get(environ)
        if method == 'POST':
            return self.post(environ)
        return self.answer(HTTPStatus.METHOD_NOT_ALLOWED, extra=(('Allow', 'GET, HEAD, POST'),))

    def get(self, environ):
        path = environ['PATH_INFO']
        if path == '/site.css':
            return self.answer(HTTPStatus.OK, (ROOT / 'site.css').read_bytes(), 'text/css')
        if path == '/index.html':
            return self.answer(HTTPStatus.SEE_OTHER, redirect='/')
        if path in {'/login', '/admin/login'}:
            return self.answer(HTTPStatus.SEE_OTHER, redirect=LOGIN_PAGE)
        if path in {'/forgot-password', '/reset-password'}:
            if not self.accounts.uses_usernames():
                return self.answer(HTTPStatus.NOT_FOUND)
            query = environ.get('QUERY_STRING', '')
            if path == '/forgot-password':
                notice = '请先通过绑定邮箱设置个人密码。' if query == 'initial=1' else ''
                contact = self.accounts.recovery_contact(self.current_session(environ))
                return self.forgot_password_page(notice, contact=contact)
            match = re.fullmatch(r'token=([A-Za-z0-9_-]{43})', query)
            return self.reset_password_page(match[1] if match else '')
        if path not in {
            '/', '/search.js', '/admin', '/credits', '/credits/history', '/credits/edit', '/credit-items.js',
            '/admin/credits', '/admin/credits/history', '/admin/credits/edit', '/admin/credits/edit.js',
        }:
            return self.answer(HTTPStatus.NOT_FOUND)
        session = self.current_session(environ)
        if path == '/':
            notice = ('密码已更新，请使用新密码登录。'
                      if not session and environ.get('QUERY_STRING') == 'password=reset' else '')
            return self.homepage(session, notice=notice)
        if not session:
            return self.answer(HTTPStatus.SEE_OTHER, redirect=LOGIN_PAGE)
        if path == '/admin':
            if session.role != 'admin':
                return self.answer(HTTPStatus.FORBIDDEN)
            details = self.accounts.student_login_details() if self.accounts.uses_usernames() else None
            return self.answer(HTTPStatus.OK, admin_page(self.accounts.students(), details))
        if path in {'/credits', '/credits/history', '/credits/edit', '/credit-items.js'}:
            if session.role != 'student':
                return self.answer(HTTPStatus.FORBIDDEN)
            if path == '/credit-items.js':
                return self.answer(HTTPStatus.OK, (ROOT / 'credit-items.js').read_bytes(), 'text/javascript')
            if path == '/credits/history':
                notices = {
                    'saved=1': '申请修改已保存，等待管理员审核。',
                    'withdrawn=1': '申请已撤回。',
                    'deleted=1': '已撤回的申请记录已删除。',
                }
                return self.show_member_history(session, notices.get(environ.get('QUERY_STRING'), ''))
            if path == '/credits/edit':
                return self.get_member_credit_edit(session, environ.get('QUERY_STRING', ''))
            notice = '申请已提交，等待管理员审核。' if environ.get('QUERY_STRING') == 'submitted=1' else ''
            return self.show_member_credits(session, notice)
        if path in {'/admin/credits', '/admin/credits/history', '/admin/credits/edit', '/admin/credits/edit.js'}:
            if session.role != 'admin':
                return self.answer(HTTPStatus.FORBIDDEN)
            if path == '/admin/credits/history':
                return self.get_admin_history(environ)
            if path == '/admin/credits/edit':
                return self.get_admin_credit_edit(environ.get('QUERY_STRING', ''))
            if path == '/admin/credits/edit.js':
                return self.answer(HTTPStatus.OK, (ROOT / 'credit-items.js').read_bytes(), 'text/javascript')
            notices = {'reviewed=1': '审核已保存。', 'deleted=1': '记录已删除，学生端积分已更新。'}
            notice = notices.get(environ.get('QUERY_STRING'), '')
            return self.show_admin_credits(notice)
        return self.answer(HTTPStatus.OK, (ROOT / 'search.js').read_bytes(), 'text/javascript')

    def post(self, environ):
        if environ.get('HTTP_ORIGIN') != self.origin:
            return self.answer(HTTPStatus.FORBIDDEN)
        path = environ['PATH_INFO']
        if path == '/logout':
            with self.state_lock:
                self.session_store.delete(self.token(environ))
            return self.answer(HTTPStatus.SEE_OTHER, redirect=LOGIN_PAGE, cookie='')
        if path not in {'/login', '/admin/students', '/credits', '/credits/edit', '/credits/withdraw', '/credits/delete',
                        '/admin/credits/review', '/admin/credits/edit', '/admin/credits/delete',
                        '/forgot-password', '/reset-password'}:
            return self.answer(HTTPStatus.NOT_FOUND)
        if path in {'/credits', '/credits/edit', '/credits/withdraw', '/credits/delete'}:
            session = self.current_session(environ)
            if not session or session.role != 'student':
                return self.answer(HTTPStatus.FORBIDDEN)
        if path == '/admin/credits/edit':
            session = self.current_session(environ)
            if not session or session.role != 'admin':
                return self.answer(HTTPStatus.FORBIDDEN)
        is_credit_form = path in {'/credits', '/credits/edit', '/admin/credits/edit'}
        max_bytes = MAX_CREDIT_FORM_BYTES if is_credit_form else MAX_FORM_BYTES
        repeated_fields = CREDIT_REPEATED_FIELDS if is_credit_form else ()
        max_fields = MAX_CREDIT_FORM_FIELDS if is_credit_form else 4
        size = environ.get('CONTENT_LENGTH') or ''
        if not re.fullmatch(r'[0-9]{1,6}', size) or not 0 < int(size) <= max_bytes:
            return self.answer(HTTPStatus.BAD_REQUEST)
        content_type = environ.get('CONTENT_TYPE', '').partition(';')[0].strip().lower()
        if content_type != 'application/x-www-form-urlencoded':
            return self.answer(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        try:
            body = environ['wsgi.input'].read(int(size)).decode('ascii')
            values = parse_qs(body, max_num_fields=max_fields, keep_blank_values=True, errors='strict')
            if any(len(items) != 1 for name, items in values.items() if name not in repeated_fields):
                return self.answer(HTTPStatus.BAD_REQUEST)
            fields = {name: items if name in repeated_fields else items[0] for name, items in values.items()}
        except (ValueError, UnicodeError):
            return self.answer(HTTPStatus.BAD_REQUEST)
        if path == '/admin/students':
            return self.change_student_access(environ, fields)
        if path == '/credits':
            return self.submit_credits(session, fields)
        if path == '/credits/edit':
            return self.edit_member_credit(session, fields)
        if path in {'/credits/withdraw', '/credits/delete'}:
            return self.manage_member_credit(session, fields, delete=path == '/credits/delete')
        if path == '/admin/credits/edit' and fields.keys() & {'member_name', 'item_key', 'score_mode'}:
            return self.edit_admin_credit(session, fields)
        if path in {'/admin/credits/review', '/admin/credits/edit'}:
            return self.review_credits(environ, fields, amend=path == '/admin/credits/edit')
        if path == '/admin/credits/delete':
            return self.delete_credit(environ, fields)
        if path in {'/forgot-password', '/reset-password'}:
            if not self.accounts.uses_usernames():
                return self.answer(HTTPStatus.NOT_FOUND)
            if path == '/forgot-password':
                return self.request_password_reset(environ, fields)
            return self.reset_password(fields)
        return self.login(environ, fields)

    def forgot_password_page(self, notice='', status=HTTPStatus.OK, *, contact=None, extra=()):
        title = '修改密码' if contact else '找回或修改密码'
        help_text = '' if contact else '<p>忘记绑定邮箱？请联系管理员核对。</p>'
        if self.mail_sender is None:
            details = f'<p>绑定邮箱：{escape(contact[1])}</p>' if contact else help_text
            content = password_page(title, '邮件服务尚未配置，请联系管理员。', details, signed_in=bool(contact))
        elif status == HTTPStatus.TOO_MANY_REQUESTS:
            content = password_page(title, notice, help_text, signed_in=bool(contact))
        else:
            username_attr = f'value="{escape(contact[0])}" readonly' if contact else 'required'
            email_attr = f'value="{escape(contact[1])}" readonly' if contact else 'required'
            form = f'''
              <form action="/forgot-password" method="post" class="credit-form">
                <label for="reset-username">账号</label>
                <input id="reset-username" name="username" autocomplete="username"
                       autocapitalize="none" maxlength="40" {username_attr}>
                <label for="reset-email">绑定邮箱</label>
                <input id="reset-email" name="email" type="email" autocomplete="email" maxlength="254" {email_attr}>
                <button class="logout-button credit-primary" type="submit">发送重置链接</button>
              </form>{help_text}'''
            content = password_page(title, notice, form, signed_in=bool(contact))
        return self.answer(status, content, extra=extra)

    def request_password_reset(self, environ, fields):
        if set(fields) != {'username', 'email'}:
            return self.answer(HTTPStatus.BAD_REQUEST)
        contact = self.accounts.recovery_contact(self.current_session(environ))
        if self.mail_sender is None:
            return self.forgot_password_page(status=HTTPStatus.SERVICE_UNAVAILABLE, contact=contact)
        username, email = contact or (fields['username'], fields['email'])
        limit_name = username.strip()[:40].lower()
        allowed, retry_after = self.allow_login(environ.get('REMOTE_ADDR', ''), f'recovery:{limit_name}')
        if not allowed:
            return self.forgot_password_page('尝试次数过多，请稍后再试。', HTTPStatus.TOO_MANY_REQUESTS,
                                             contact=contact, extra=(('Retry-After', str(retry_after)),))
        recipient = self.accounts.request_password_reset(username, email)
        if recipient:
            self.mail_executor.submit(self.send_reset_link, *recipient)
        return self.forgot_password_page('如果账号和绑定邮箱匹配，重置链接会发送至该邮箱。请检查收件箱和垃圾邮件。', contact=contact)

    def send_reset_link(self, email, token):
        url = f'{self.origin}/reset-password?{urlencode({"token": token})}'
        try:
            self.mail_sender(email, url)
        except MailDeliveryError:
            self.accounts.cancel_password_reset(token)
            LOGGER.warning('Password recovery delivery failed.')

    def reset_password_page(self, token, notice='', status=HTTPStatus.OK):
        if not self.accounts.reset_token_valid(token):
            return self.answer(HTTPStatus.BAD_REQUEST,
                               password_page('重置密码', '链接无效或已过期。',
                                             '<p><a href="/forgot-password">重新申请重置链接</a></p>'))
        form = f'''
            <form action="/reset-password" method="post" class="credit-form">
              <input name="token" type="hidden" value="{escape(token)}">
              <label for="new-password">新密码（至少 {RESET_PASSWORD_MIN_LENGTH} 个字符）</label>
              <input id="new-password" name="password" type="password" autocomplete="new-password"
                     minlength="{RESET_PASSWORD_MIN_LENGTH}" maxlength="{RESET_PASSWORD_MAX_LENGTH}" required>
              <label for="confirm-password">确认新密码</label>
              <input id="confirm-password" name="confirm" type="password" autocomplete="new-password"
                     minlength="{RESET_PASSWORD_MIN_LENGTH}" maxlength="{RESET_PASSWORD_MAX_LENGTH}" required>
              <button class="logout-button credit-primary" type="submit">保存新密码</button>
            </form>'''
        return self.answer(status, password_page('重置密码', notice, form))

    def reset_password(self, fields):
        if set(fields) != {'token', 'password', 'confirm'}:
            return self.answer(HTTPStatus.BAD_REQUEST)
        token = fields['token']
        password = fields['password']
        if password != fields['confirm'] or not valid_new_password(password):
            notice = (f'请两次输入相同的新密码，长度为 {RESET_PASSWORD_MIN_LENGTH}–{RESET_PASSWORD_MAX_LENGTH} 个字符，'
                      '且不能使用统一初始密码。')
            return self.reset_password_page(token, notice, HTTPStatus.UNPROCESSABLE_ENTITY)
        if not self.accounts.reset_password(token, password):
            return self.reset_password_page(token)
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/?password=reset#login', cookie='')

    def show_member_credits(self, session, notice='', draft=None, status=HTTPStatus.OK):
        records = self.credit_requests.for_member(session.name)
        content = member_content(records, secrets.token_urlsafe(24), draft or {})
        return self.answer(status, credit_page('我的积分申请', content, notice, session.watermark))

    def show_member_history(self, session, notice='', status=HTTPStatus.OK):
        content = member_history(self.credit_requests.for_member(session.name))
        return self.answer(status, credit_page('积分记录', content, notice, session.watermark))

    def show_member_edit(self, session, record, notice='', draft=None, status=HTTPStatus.OK):
        content = member_edit_content(record, draft)
        return self.answer(status, credit_page('编辑积分申请', content, notice, session.watermark))

    def get_member_credit_edit(self, session, query):
        request_id = credit_query_id(query)
        if not request_id:
            return self.answer(HTTPStatus.BAD_REQUEST)
        record = self.credit_requests.for_member_request(session.name, request_id)
        if record is None:
            return self.answer(HTTPStatus.NOT_FOUND)
        if not record.pending:
            return self.show_member_history(session, '只有待审核申请可以编辑。', HTTPStatus.CONFLICT)
        return self.show_member_edit(session, record)

    def edit_member_credit(self, session, fields):
        request_id = credit_record_number(fields.get('request_id', ''))
        revision = credit_record_number(fields.get('revision', ''))
        if not request_id or revision is None:
            return self.answer(HTTPStatus.BAD_REQUEST)
        record = self.credit_requests.for_member_request(session.name, request_id)
        if record is None:
            return self.answer(HTTPStatus.NOT_FOUND)
        conflict = '这条申请已更新、审核或撤回。请打开积分记录查看当前状态。'
        if not record.pending or record.revision != revision:
            return self.show_member_history(session, conflict, HTTPStatus.CONFLICT)
        try:
            key = editable_credit_item(record).key
            expected, values, details = credit_form_entry(key, fields, editing=True)
            if fields.keys() != expected | {'request_id', 'revision'}:
                raise ValueError('Incomplete or unexpected credit application fields.')
            edited = self.credit_requests.edit_pending(session.name, request_id, revision, *values, **details)
        except CREDIT_FORM_ERRORS as error:
            return self.show_member_edit(session, record, str(error), fields, HTTPStatus.UNPROCESSABLE_ENTITY)
        except ValueError:
            return self.show_member_edit(session, record, CREDIT_FORM_NOTICE, fields, HTTPStatus.UNPROCESSABLE_ENTITY)
        if edited is None:
            return self.show_member_history(session, conflict, HTTPStatus.CONFLICT)
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/credits/history?saved=1')

    def manage_member_credit(self, session, fields, *, delete):
        request_id = credit_record_number(fields.get('request_id', ''))
        if fields.keys() != {'request_id'} or not request_id:
            return self.answer(HTTPStatus.BAD_REQUEST)
        record = self.credit_requests.for_member_request(session.name, request_id)
        if record is None:
            return self.answer(HTTPStatus.NOT_FOUND)
        if delete:
            if not self.credit_requests.delete(request_id, session.name, own_withdrawn=True):
                return self.show_member_history(session, '只有已撤回的申请记录可以删除。', HTTPStatus.CONFLICT)
            return self.answer(HTTPStatus.SEE_OTHER, redirect='/credits/history?deleted=1')
        if not self.credit_requests.withdraw_pending(session.name, request_id):
            return self.show_member_history(session, '只有待审核申请可以撤回。', HTTPStatus.CONFLICT)
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/credits/history?withdrawn=1')

    def show_admin_credits(self, notice='', draft=None, status=HTTPStatus.OK):
        student_names = [name for _, name, _, _ in self.accounts.students()]
        content = admin_content(self.credit_requests.all(), draft or {}, student_names)
        return self.answer(status, credit_page('积分申请审核', content, notice))

    def show_admin_history(self, member, notice='', status=HTTPStatus.OK):
        content = admin_history(self.credit_requests.for_member(member), member)
        return self.answer(status, credit_page('学生积分记录', content, notice))

    def show_admin_credit_edit(self, record, notice='', draft=None, status=HTTPStatus.OK):
        student_names = [name for _, name, _, _ in self.accounts.students()]
        content = admin_review_edit_content(record, draft or {}, student_names)
        return self.answer(status, credit_page('编辑审核结果', content, notice))

    def get_admin_credit_edit(self, query):
        request_id = credit_query_id(query)
        if not request_id:
            return self.answer(HTTPStatus.BAD_REQUEST)
        record = self.credit_requests.get_request(request_id)
        if record is None:
            return self.answer(HTTPStatus.NOT_FOUND)
        if record.coefficient is None or record.withdrawn_at:
            return self.show_admin_history(record.member_name, '只有已审核的申请可以编辑审核结果。', HTTPStatus.CONFLICT)
        return self.show_admin_credit_edit(record)

    def edit_admin_credit(self, session, fields):
        request_id = credit_record_number(fields.get('request_id', ''))
        revision = credit_record_number(fields.get('revision', ''))
        if not request_id or revision is None:
            return self.answer(HTTPStatus.BAD_REQUEST)
        record = self.credit_requests.get_request(request_id)
        if record is None:
            return self.answer(HTTPStatus.NOT_FOUND)
        conflict = '申请状态或审核结果已更新，请查看当前记录。'
        if record.coefficient is None or record.withdrawn_at or record.revision != revision:
            return self.show_admin_history(record.member_name, conflict, HTTPStatus.CONFLICT)

        member = fields.get('member_name', '')
        student_names = {name for _, name, _, _ in self.accounts.students()}
        item = fields.get('item_key', '')
        original = editable_credit_item(record)
        score_mode = fields.get('score_mode', '')
        common = {'request_id', 'revision', 'member_name', 'item_key', 'submitted_at', 'reviewed_at', 'reviewed_by', 'score_mode'}
        try:
            if member != record.member_name and member not in student_names:
                raise ValueError('Unknown member.')
            if item not in CREDIT_ITEMS_BY_KEY and item != original.key:
                raise ValueError('Unknown credit item.')
            if score_mode not in {'coefficient', 'approved_points'}:
                raise ValueError('Invalid score mode.')
            entry_fields, values, details = credit_form_entry(item, fields, editing=True, admin=True)
            if fields.keys() - {'reason'} != common | entry_fields | {score_mode}:
                raise ValueError('Incomplete or unexpected credit fields.')
            points, reason, start, end = values
            item_key, item_label = record.item_key, record.item_label
            if item != original.key:
                selected = CREDIT_ITEMS_BY_KEY[item]
                item_key, item_label = item, f'{selected.group} · {selected.label}'
            updated = self.credit_requests.edit_reviewed(
                request_id, revision, actor=session.name, member_name=member, item_key=item_key, item_label=item_label,
                requested_points=points, reason=reason, start_date=start or None, end_date=end or None,
                submitted_at=credit_edit_timestamp(fields['submitted_at']), reviewed_by=fields['reviewed_by'],
                reviewed_at=credit_edit_timestamp(fields['reviewed_at']), review_reason=fields.get('reason', ''),
                **{score_mode: fields[score_mode]}, **details,
            )
        except CREDIT_FORM_ERRORS as error:
            return self.show_admin_credit_edit(record, str(error), fields, HTTPStatus.UNPROCESSABLE_ENTITY)
        except ValueError:
            notice = '请检查申请人、积分事项、日期、申请积分和审核信息。审核时间不得早于申请时间。'
            return self.show_admin_credit_edit(record, notice, fields, HTTPStatus.UNPROCESSABLE_ENTITY)
        if updated is None:
            current = self.credit_requests.get_request(request_id)
            return self.show_admin_history((current or record).member_name, conflict, HTTPStatus.CONFLICT)
        query = urlencode({'member': updated.member_name, 'updated': '1'})
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin/credits/history?' + query)

    def get_admin_history(self, environ):
        query = environ.get('QUERY_STRING', '')
        if not query:
            return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin/credits#reviewed-credits')
        try:
            params = parse_qs(query, max_num_fields=3, keep_blank_values=True, errors='strict')
        except ValueError:
            return self.answer(HTTPStatus.BAD_REQUEST)
        if not {'member'} <= params.keys() <= {'member', 'deleted', 'updated'} or any(len(values) != 1 for values in params.values()):
            return self.answer(HTTPStatus.BAD_REQUEST)
        member = params['member'][0].strip()
        if not 0 < len(member) <= 40 or '\x00' in member:
            return self.answer(HTTPStatus.BAD_REQUEST)
        notice = '记录已删除，学生端积分已更新。' if params.get('deleted') == ['1'] else ''
        if params.get('updated') == ['1']:
            notice = '审核结果已更新，成员端积分已同步。'
        return self.show_admin_history(member, notice)

    def submit_credits(self, session, fields):
        legacy_fields = {'requested_points', 'reason', 'request_token'}
        try:
            if legacy_fields <= fields.keys() <= legacy_fields | {'item_key', 'start_date', 'end_date'}:
                item = CREDIT_ITEMS_BY_KEY.get(fields.get('item_key', ''))
                if item is None:
                    return self.show_member_credits(
                        session, '请选择管理细则中的具体事项。', fields, HTTPStatus.UNPROCESSABLE_ENTITY
                    )
                self.credit_requests.submit(
                    session.name, fields['requested_points'], fields['reason'], fields['request_token'],
                    item_key=item.key, item_label=f'{item.group} · {item.label}',
                    start_date=fields.get('start_date'), end_date=fields.get('end_date'),
                )
            else:
                prefixes = ('points.', 'reason.', 'start.', 'end.')
                keys = dict.fromkeys(name.partition('.')[2] for name in fields if name.startswith(prefixes))
                if not keys or any(key not in CREDIT_ITEMS_BY_KEY for key in keys):
                    return self.show_member_credits(
                        session, '请从分类中添加至少一项有效的积分事项。', fields, HTTPStatus.UNPROCESSABLE_ENTITY
                    )
                expected = {'request_token'}
                previous = {'request_token'}
                entries = []
                details = {}
                for key in keys:
                    entry_fields, values, entry_details = credit_form_entry(key, fields)
                    expected.update(entry_fields)
                    previous.update((f'points.{key}', f'reason.{key}'))
                    if 'mentored_publications' in entry_details:
                        details.setdefault('mentored_publications', {}).update(entry_details.pop('mentored_publications'))
                    details.update(entry_details)
                    item = CREDIT_ITEMS_BY_KEY[key]
                    entries.append((key, f'{item.group} · {item.label}', *values))
                is_legacy_batch = not details and fields.keys() == previous
                if fields.keys() != expected and not is_legacy_batch:
                    raise ValueError('Incomplete or unexpected credit application fields.')
                self.credit_requests.submit_batch(session.name, entries, fields['request_token'], **details)
        except CREDIT_FORM_ERRORS as error:
            return self.show_member_credits(session, str(error), fields, HTTPStatus.UNPROCESSABLE_ENTITY)
        except ValueError:
            return self.show_member_credits(session, CREDIT_FORM_NOTICE, fields, HTTPStatus.UNPROCESSABLE_ENTITY)
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/credits?submitted=1')

    def review_credits(self, environ, fields, *, amend=False):
        session = self.current_session(environ)
        if not session or session.role != 'admin':
            return self.answer(HTTPStatus.FORBIDDEN)
        required_fields = {'request_id', 'coefficient'}
        if amend:
            required_fields.add('revision')
        if not required_fields <= fields.keys() <= required_fields | {'reason', 'revision'}:
            return self.answer(HTTPStatus.BAD_REQUEST)
        request_id = credit_record_number(fields['request_id'])
        revision = credit_record_number(fields.get('revision', '0'))
        if not request_id or revision is None:
            return self.answer(HTTPStatus.BAD_REQUEST)
        record = None
        if amend:
            record = self.credit_requests.get_request(request_id)
            if record is None:
                return self.answer(HTTPStatus.NOT_FOUND)
            if record.coefficient is None or record.withdrawn_at or record.revision != revision:
                return self.show_admin_history(record.member_name, '申请状态或审核结果已更新，请查看当前记录。',
                                               HTTPStatus.CONFLICT)
        try:
            reviewed = self.credit_requests.review(
                request_id, fields['coefficient'], fields.get('reason', ''), session.name, revision=revision, amend=amend,
            )
        except ValueError as error:
            notice = (str(error) if isinstance(error, CreditOverlapError)
                      else '审核系数请输入非负数，例如 0、0.5 或 6/9。分母须大于 0。审核理由选填，最多 1000 字。')
            if record is not None:
                return self.show_admin_credit_edit(record, notice, fields, HTTPStatus.UNPROCESSABLE_ENTITY)
            return self.show_admin_credits(notice, fields, HTTPStatus.UNPROCESSABLE_ENTITY)
        if reviewed is None:
            if record is not None:
                return self.show_admin_history(record.member_name, '申请状态或审核结果已更新，请查看当前记录。',
                                               HTTPStatus.CONFLICT)
            return self.show_admin_credits('这条申请已更新、撤回或处理，请按当前列表审核。', status=HTTPStatus.CONFLICT)
        if amend:
            query = urlencode({'member': reviewed.member_name, 'updated': '1'})
            return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin/credits/history?' + query)
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin/credits?reviewed=1')

    def delete_credit(self, environ, fields):
        session = self.current_session(environ)
        if not session or session.role != 'admin':
            return self.answer(HTTPStatus.FORBIDDEN)
        if not {'request_id'} <= fields.keys() <= {'request_id', 'member'} or not re.fullmatch(r'[0-9]{1,19}', fields['request_id']):
            return self.answer(HTTPStatus.BAD_REQUEST)
        member = fields.get('member', '').strip()
        if 'member' in fields and (not 0 < len(member) <= 40 or '\x00' in member):
            return self.answer(HTTPStatus.BAD_REQUEST)
        try:
            deleted = self.credit_requests.delete(int(fields['request_id']), session.name)
        except ValueError:
            return self.answer(HTTPStatus.BAD_REQUEST)
        if not deleted:
            notice = '这条积分记录已删除或已不存在。'
            if member:
                return self.show_admin_history(member, notice, status=HTTPStatus.CONFLICT)
            return self.show_admin_credits(notice, status=HTTPStatus.CONFLICT)
        if member:
            params = urlencode({'member': member, 'deleted': '1'})
            return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin/credits/history?' + params)
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin/credits?deleted=1')

    def change_student_access(self, environ, fields):
        session = self.current_session(environ)
        if not session or session.role != 'admin':
            return self.answer(HTTPStatus.FORBIDDEN)
        account = fields.get('account', '')
        enabled = fields.get('enabled', '')
        number = fields.get('card', '').strip()
        if not re.fullmatch(r'[a-f0-9]{64}', account):
            return self.answer(HTTPStatus.BAD_REQUEST)
        key = bytes.fromhex(account)
        with self.state_lock:
            if 'card' in fields and 'enabled' not in fields and re.fullmatch(r'[0-9]{1,24}', number):
                changed = self.accounts.fill_student_card(key, number)
            elif 'card' not in fields and enabled in {'0', '1'}:
                changed = self.accounts.change_student_access(key, int(enabled))
            else:
                return self.answer(HTTPStatus.BAD_REQUEST)
        if not changed:
            return self.answer(HTTPStatus.NOT_FOUND)
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin')

    def allow_login(self, ip, name):
        now = monotonic()
        with self.state_lock:
            if now >= self.purge_attempts_at:
                self.attempts = {
                    key: queue for key, queue in self.attempts.items()
                    if queue and queue[-1] > now - key[2]
                }
                self.purge_attempts_at = now + 60

            queues = []
            for scope, value, window, limit in (
                ('site', '', 60, 240),
                ('ip', ip, 60, 12),
                ('name', name, 300, 12),
            ):
                key = (scope, value, window)
                queue = self.attempts.get(key)
                if queue is None:
                    queue = deque()
                while queue and queue[0] <= now - window:
                    queue.popleft()
                if len(queue) >= limit:
                    return False, max(1, int(queue[0] + window - now) + 1)
                queues.append((key, queue))
            for key, queue in queues:
                self.attempts[key] = queue
                queue.append(now)
        return True, 0

    def login(self, environ, fields):
        if set(fields) != {'name', 'credential'}:
            return self.answer(HTTPStatus.BAD_REQUEST)
        name = fields.get('name', '').strip()
        credential = fields.get('credential', '')
        username_login = self.accounts.uses_usernames()
        limit_name = name[:40].lower() if username_login else name[:40]
        allowed, retry_after = self.allow_login(environ.get('REMOTE_ADDR', ''), limit_name)
        if not allowed:
            return self.homepage(
                status=HTTPStatus.TOO_MANY_REQUESTS,
                notice='尝试次数过多，请稍后再试。',
                extra=(('Retry-After', str(retry_after)),),
            )

        if username_login:
            login = self.accounts.verify_login(name, credential)
            if login is None:
                return self.homepage(status=HTTPStatus.UNAUTHORIZED, notice='账号或密码不匹配。')
            if login.initial_default:
                return self.answer(HTTPStatus.SEE_OTHER, redirect='/forgot-password?initial=1')
            watermark = login.name if login.role == 'student' else None
            if watermark and login.card_tail:
                watermark += f' · 一卡通尾号 {login.card_tail}'
            return self.start_login_session(environ, login.role, login.student_key, login.name,
                                            watermark, login.admin_salt)

        role = None
        student_key = None
        admin_salt = None
        watermark = None
        card_number = credential.strip()
        if 0 < len(name) <= 40 and '\x00' not in name and 0 < len(credential) <= 128:
            admin_salt = self.accounts.verify_admin_salt(name, credential)
            if admin_salt is not None:
                role = 'admin'
            elif re.fullmatch(r'[0-9]{1,24}', card_number):
                student_key = self.accounts.student_key(name, card_number)

        if student_key is not None and self.accounts.student_enabled(student_key):
            role = 'student'
            watermark = name
            if len(card_number) >= 7:
                watermark += f' · 一卡通尾号 {card_number[-2:]}'
        if role is None:
            member = next(((enabled, source) for _, member_name, enabled, source in self.accounts.students()
                           if member_name == name), None)
            member_state = ('unknown' if member is None else 'pending' if member[1] == 'pending'
                            else 'enabled' if member[0] else 'disabled')
            credential_format = ('ascii_digits' if re.fullmatch(r'[0-9]{1,24}', card_number)
                                 else 'non_ascii_digits' if card_number.isdecimal() else 'other')
            LOGGER.warning(
                'Login rejected: member_state=%s name_chars=%d credential_chars=%d '
                'credential_format=%s name_backticks=%s credential_backticks=%s '
                'name_invisible=%s credential_invisible=%s',
                member_state, len(name), len(credential), credential_format,
                '`' in name, '`' in credential,
                any(char in name for char in '\u200b\u200c\u200d\ufeff'),
                any(char in credential for char in '\u200b\u200c\u200d\ufeff'),
            )
            return self.homepage(status=HTTPStatus.UNAUTHORIZED, notice='姓名或登录凭据不匹配。')
        return self.start_login_session(environ, role, student_key, name, watermark, admin_salt)

    def start_login_session(self, environ, role, student_key, name, watermark, admin_salt):
        with self.state_lock:
            self.session_store.delete(self.token(environ))
            token = secrets.token_urlsafe(32)
            session = self.session_store.create(
                token, role, student_key, name, watermark, int(time()) + SESSION_SECONDS, admin_salt=admin_salt
            )
            if session is None:
                return self.homepage(status=HTTPStatus.UNAUTHORIZED, notice='登录凭据已更新，请重新登录。')
        return self.answer(HTTPStatus.SEE_OTHER, redirect='/admin' if role == 'admin' else '/', cookie=token)


class LocalRequestHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        pass


def public_origin(value):
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as error:
        raise argparse.ArgumentTypeError('Expected an HTTPS origin, such as https://lab.example.edu.') from error
    if (url.scheme != 'https' or not re.fullmatch(r'[a-z0-9.-]+(?::[0-9]+)?', url.netloc, re.IGNORECASE)
            or url.path not in {'', '/'} or url.query or url.fragment or port == 0):
        raise argparse.ArgumentTypeError('Expected an HTTPS origin, such as https://lab.example.edu.')
    suffix = f':{port}' if port not in {None, 443} else ''
    return f'https://{url.hostname}{suffix}'


def main():
    cli = argparse.ArgumentParser(description='Serve the lab site locally or behind an HTTPS reverse proxy.')
    cli.add_argument('--port', default=8765, type=int)
    cli.add_argument('--data-dir', default=DEFAULT_DATA, type=Path, help='Private directory containing the account database')
    cli.add_argument('--public-origin', type=public_origin, help='HTTPS origin used by a local reverse proxy')
    cli.add_argument('--set-admin', metavar='NAME')
    args = cli.parse_args()
    if not 0 <= args.port <= 65535 or (args.public_origin and not args.port):
        cli.error('Choose an available TCP port.')
    data_dir = args.data_dir.resolve()
    if data_dir.is_relative_to(ROOT) and not data_dir.is_relative_to(DEFAULT_DATA):
        cli.error('--data-dir must be inside .lab-data or outside this repository.')
    database = data_dir / 'lab_accounts.sqlite3'
    if args.set_admin:
        name = args.set_admin.strip()
        if not 0 < len(name) <= 40:
            cli.error('Administrator name must contain 1–40 characters.')
        password = getpass('Administrator password: ')
        if not 12 <= len(password) <= 128 or not password.strip() or password.strip().isdecimal():
            cli.error('Use 12–128 characters and a password other than a numeric card number.')
        if password != getpass('Confirm administrator password: '):
            cli.error('The passwords do not match.')
        data_dir.mkdir(parents=True, exist_ok=True)
        Accounts(database).set_admin(name, password)
        print('Administrator configured.', flush=True)
        return

    if not database.is_file():
        cli.error('Run build_lab_site.py to import the private documents and roster first.')
    accounts = Accounts(database)
    documents = accounts.documents()
    if not documents:
        cli.error('Run build_lab_site.py to rebuild the private documents from the Word files.')
    if args.public_origin:
        try:
            from waitress import serve
        except ImportError:
            cli.error('Install the dependencies with python -m pip install -r requirements.txt.')
        print(f'Lab site: {args.public_origin}', flush=True)
        serve(
            LabSite(accounts, documents, args.public_origin, data_dir=data_dir),
            host='127.0.0.1',
            port=args.port,
            trusted_proxy='127.0.0.1',
            trusted_proxy_headers={'x-forwarded-for', 'x-forwarded-proto'},
            max_request_header_size=16 * 1024,
            max_request_body_size=MAX_CREDIT_FORM_BYTES,
        )
        return

    with closing(make_server('127.0.0.1', args.port, None, handler_class=LocalRequestHandler)) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        server.set_app(LabSite(accounts, documents, origin, data_dir=data_dir))
        print(f'Local site: {origin}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
