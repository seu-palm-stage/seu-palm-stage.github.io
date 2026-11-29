from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape
from itertools import zip_longest
from urllib.parse import urlencode

from credit_items import (
    CREDIT_ITEMS, CREDIT_ITEMS_BY_KEY, CreditItem, MENTORED_FRONTIER_PAPER, MENTORED_PAPER,
    MENTORED_PAPER_KEYS, MENTOR_MONTHLY, MONTHLY_SCORE_NOTICE, PAPER_PUBLICATION, PROJECTS,
    PROJECT_PARTICIPATION_LIMIT, RECRUITMENT_INTERVIEW,
)
from credit_progress import number_text as number
from credit_requests import (
    COEFFICIENT_PATTERN, INTERVIEW_NAME_FIELD, MAX_INTERVIEW_NAMES, MAX_INTERVIEW_NAME_LENGTH,
    MAX_MENTEES, MAX_MENTEE_NAME_LENGTH, MAX_MENTORED_DIRECTION_LENGTH, MAX_MENTORED_PUBLICATIONS,
    MENTEE_FIELDS, MENTORED_DIRECTION_FIELD, MENTORED_PUBLICATION_FIELDS, MENTORED_PUBLICATION_LENGTHS, sum_points,
)


BEIJING = timezone(timedelta(hours=8))
MENTORED_PUBLICATION_LABELS = ('被带教学生姓名', '论文标题', '会议或期刊')
MENTORED_DIRECTION_LABEL = '对应前沿方向'


def paper_input_columns(key):
    columns = tuple(zip(MENTORED_PUBLICATION_FIELDS, MENTORED_PUBLICATION_LABELS, MENTORED_PUBLICATION_LENGTHS))
    if key == MENTORED_FRONTIER_PAPER:
        columns += ((MENTORED_DIRECTION_FIELD, MENTORED_DIRECTION_LABEL, MAX_MENTORED_DIRECTION_LENGTH),)
    return tuple((f'{name}.{key}', label, limit) for name, label, limit in columns)


def review_coefficient_text(record):
    source = record.coefficient_text
    return source if source is not None and '/' in source else number(record.coefficient)


def time_tag(value):
    local = datetime.fromisoformat(value).astimezone(BEIJING)
    return f'<time datetime="{local.isoformat()}">{local:%Y-%m-%d %H:%M:%S}</time>'


def service_date_range(start, end):
    if not start and not end:
        return '原申请未填写日期'
    dates = [f'<time datetime="{escape(value)}">{escape(value)}</time>' if value else '未填写'
             for value in (start, end)]
    return dates[0] if start == end else ' 至 '.join(dates)


def request_status(approved_points):
    if approved_points is None:
        return '待审核'
    if not approved_points:
        return '未计分'
    return '已计分' if approved_points > 0 else '已扣分'


def review_details(record, approved_points=None):
    if record.coefficient is None:
        return ''
    score = (f'<dt>实得积分</dt><dd class="credit-reason">{number(approved_points)} 分</dd>'
             if approved_points is not None else '')
    reason = record.review_reason or ''
    reason_row = f'<dt>审核理由</dt><dd class="credit-reason">{escape(reason)}</dd>' if reason.strip() else ''
    return f'''
          <dt>审核系数</dt><dd class="credit-reason">{escape(review_coefficient_text(record))}</dd>
          {score}
          {reason_row}
          <dt>审核人</dt><dd>{escape(record.reviewed_by)}</dd>
          <dt>审核时间</dt><dd>{time_tag(record.reviewed_at)}</dd>'''


def request_delete(record, *, member=None, own_withdrawn=False):
    context = f'<input type="hidden" name="member" value="{escape(member)}">' if member is not None else ''
    if own_withdrawn:
        action, label, confirmation = '/credits/delete', '删除记录', '确认删除这条已撤回的申请记录？'
    else:
        action, label, confirmation = '/admin/credits/delete', '删除申请', '确认删除这条申请并更新累计积分？'
    return f'''<details class="credit-delete">
      <summary>{label}</summary>
      <form action="{action}" method="post">
        <input type="hidden" name="request_id" value="{escape(str(record.id))}">
        {context}
        <p>{confirmation}</p>
        <button class="logout-button credit-delete-confirm" type="submit">确认删除</button>
      </form>
    </details>'''


def member_request_actions(record):
    if record.withdrawn_at:
        return request_delete(record, own_withdrawn=True)
    if not record.pending:
        return ''
    return f'''<div class="credit-delete">
      <a href="/credits/edit?id={record.id}">编辑申请</a>
      <details>
        <summary>撤回申请</summary>
        <form action="/credits/withdraw" method="post">
          <input type="hidden" name="request_id" value="{record.id}">
          <p>确认撤回这条待审核申请？</p>
          <button class="logout-button credit-delete-confirm" type="submit">确认撤回</button>
        </form>
      </details>
    </div>'''


def request_item_label(record):
    label = record.item_label or '原申请未填写事项'
    item = CREDIT_ITEMS_BY_KEY.get(record.item_key)
    group, separator, detail = label.partition(' · ')
    if item and separator and group in {PROJECTS, PAPER_PUBLICATION} and item.group in {PROJECTS, PAPER_PUBLICATION}:
        return f'{item.group} · {detail}'
    return label


def request_item_details(record):
    if record.mentee_periods:
        label = '带教明细'
        details = (f'{escape(period.name)} · {service_date_range(period.start_date, period.end_date)}'
                   f' · {period.months} 个月 · {number(period.points)} 分' for period in record.mentee_periods)
    elif record.interview_names:
        label = '面试学生名单'
        details = map(escape, record.interview_names)
    elif record.mentored_publications:
        publications = []
        for paper in record.mentored_publications:
            fields = tuple(zip(MENTORED_PUBLICATION_LABELS, (paper.student_name, paper.title, paper.venue)))
            if paper.direction:
                fields += ((MENTORED_DIRECTION_LABEL, paper.direction),)
            summary = ''.join(f'<dt>{field}</dt><dd class="credit-reason">{escape(value)}</dd>' for field, value in fields)
            publications.append(f'<li><dl class="credit-record">{summary}</dl></li>')
        return f'<dt>带教论文</dt><dd><ol>{"".join(publications)}</ol></dd>'
    else:
        return ''
    rows = ''.join(f'<li>{detail}</li>' for detail in details)
    return f'<dt>{label}</dt><dd><ul class="credit-reason">{rows}</ul></dd>'


def request_card(record, *, show_member=False, review_form=''):
    approved_points = record.approved_points
    status = request_status(approved_points)
    name = f'<h3>{escape(record.member_name)}</h3>' if show_member else ''
    return f'''<article class="credit-card">
      <header class="credit-card-heading">{name}<span>{status}</span></header>
      <dl class="credit-record">
        <dt>申请时间</dt><dd>{time_tag(record.submitted_at)}</dd>
        <dt>积分事项</dt><dd>{escape(request_item_label(record))}</dd>
        <dt>服务日期</dt><dd>{service_date_range(record.start_date, record.end_date)}</dd>
        <dt>申请积分</dt><dd>{number(record.requested_points)} 分</dd>
        {request_item_details(record)}
        <dt>申请理由</dt><dd class="credit-reason">{escape(record.reason)}</dd>
        {review_details(record, approved_points)}
      </dl>
      {review_form}
      {request_delete(record) if show_member else ''}
    </article>'''


def mentee_fields(name='', start='', end=''):
    name_field, start_field, end_field = MENTEE_FIELDS
    return f'''<fieldset class="credit-basket-entry credit-entry-fields" data-mentee-row>
              <legend>带教对象</legend>
              <label>本科生或研零生姓名
                <input type="text" name="{name_field}" maxlength="{MAX_MENTEE_NAME_LENGTH}"
                       value="{escape(name)}" data-mentee-name required>
              </label>
              <div class="credit-entry-dates">
                <label>开始日期
                  <input type="date" name="{start_field}" value="{escape(start)}"
                         min="0001-01-01" max="9999-12-31" data-credit-start required>
                </label>
                <label>结束日期
                  <input type="date" name="{end_field}" value="{escape(end)}"
                         min="0001-01-01" max="9999-12-31" data-credit-end required>
                </label>
              </div>
              <p class="credit-notice" data-mentee-overlap role="status" hidden>本次申请中同一学生的带教日期重叠，请调整日期或移除重复条目。</p>
              <output data-mentee-points>—</output>
              <button class="logout-button" type="button" data-mentee-remove hidden>移除带教对象</button>
            </fieldset>'''


def mentoring_fields(mentees, *, admin=False):
    rows = ''.join(mentee_fields(*row) for row in mentees) or mentee_fields()
    mode = ' data-mentee-admin' if admin else ''
    total_label = '按带教日期计算的参考积分' if admin else '申请积分合计'
    return f'''<div class="credit-entry-fields" data-mentee-form data-mentee-limit="{MAX_MENTEES}"{mode}>
            <p class="credit-item-rule">每人每满一个月计 0.5 分，不足一个月的部分不计分。起止当天均计入，例如 3 月 10 日至 4 月 9 日计 1 个月。</p>
            <p class="credit-item-rule">同一申请人为同一学生申报的带教日期不得重叠。带教不同学生时，请分别填写各自的起止日期。</p>
            <div class="credit-entries" data-mentee-rows>{rows}</div>
            <button class="logout-button" type="button" data-mentee-add>添加带教对象</button>
            <div><strong>{total_label}</strong> <output data-mentee-total>—</output></div>
            <p class="credit-notice" data-mentee-zero hidden>带教积分合计须大于 0 分才能提交。</p>
            <template data-mentee-template>{mentee_fields()}</template>
          </div>'''


def interview_name_field(name=''):
    return f'''<div class="credit-basket-entry credit-entry-fields" data-interview-row>
              <label>面试学生姓名
                <input type="text" name="{INTERVIEW_NAME_FIELD}" maxlength="{MAX_INTERVIEW_NAME_LENGTH}"
                       value="{escape(name)}" data-interview-name required>
              </label>
              <button class="logout-button" type="button" data-interview-remove hidden>移除面试学生</button>
            </div>'''


def interview_fields(names, *, admin=False):
    rows = ''.join(interview_name_field(name) for name in names) or interview_name_field()
    total_label = '按人次计算的参考积分' if admin else '申请积分合计'
    return f'''<div class="credit-entry-fields" data-interview-form data-interview-limit="{MAX_INTERVIEW_NAMES}">
            <div class="credit-entries" data-interview-rows>{rows}</div>
            <button class="logout-button" type="button" data-interview-add>添加面试学生</button>
            <div><strong>{total_label}</strong> <output data-interview-total>—</output></div>
            <template data-interview-template>{interview_name_field()}</template>
          </div>'''


def paper_fields(columns, row):
    inputs = []
    for index, ((field, label, limit), value) in enumerate(zip(columns, row)):
        focus = ' data-paper-name' if index == 0 else ''
        inputs.append(f'''<label>{label}
                <input name="{field}" type="text" maxlength="{limit}" value="{escape(value)}"{focus} required>
              </label>''')
    return f'''<fieldset class="credit-basket-entry credit-entry-fields" data-paper-row>
              <legend>论文信息</legend>
              {''.join(inputs)}
              <button class="logout-button" type="button" data-paper-remove hidden>移除论文</button>
            </fieldset>'''


def mentored_publication_fields(key, publications):
    columns = paper_input_columns(key)
    template = paper_fields(columns, ('',) * len(columns))
    rows = ''.join(paper_fields(columns, paper) for paper in publications) or template
    return f'''<div class="credit-entry-fields" data-paper-form data-paper-limit="{MAX_MENTORED_PUBLICATIONS}">
            <div class="credit-entries" data-paper-rows>{rows}</div>
            <button class="logout-button" type="button" data-paper-add>添加论文</button>
            <template data-paper-template>{template}</template>
          </div>'''


def monthly_score_fields(item):
    key = escape(item.key)
    required = ''
    notice = '所选日期不足 1 个完整月，申请积分为 0 分。'
    if item.required_months is not None:
        required = f' data-project-required-months="{item.required_months}"'
        notice = f'此项起止日期向下取整后须为 {item.required_months} 个完整月。'
    return f'''<div class="credit-entry-fields" data-project-score data-project-rate="{item.points_per_month}"{required}>
            <div><label for="project-points-{key}">申请积分</label>
              <output id="project-points-{key}" for="start-{key} end-{key}" data-project-total>—</output></div>
            <p class="credit-notice" data-project-note hidden>{notice}</p>
          </div>'''


def credit_item_fields(item, points='', reason='', *, start='', end='', mentees=(), interview_names=(), publications=(),
                       admin=False, dates_required=True):
    key = escape(item.key)
    label = escape(item.label)
    reason_label = '具体事项和申请理由' if item.key == 'other' else '申请理由'
    rule_id = f'credit-rule-{key}'
    guidance = f'<p id="{rule_id}" class="credit-item-rule">{escape(item.rule)}</p>' if item.rule else ''
    described_by = f'aria-describedby="{rule_id}" ' if item.rule else ''
    date_notice = date_description = ''
    if item.date_notice:
        date_notice_id = f'credit-date-notice-{key}'
        date_notice = f'<p id="{date_notice_id}" class="credit-notice">{escape(item.date_notice)}</p>'
        date_description = f'aria-describedby="{date_notice_id}" '
    points_label = '申请积分合计' if item.key in MENTORED_PAPER_KEYS else '申请积分'
    points_input = f'''
            <label for="points-{key}">{points_label}</label>
            <input id="points-{key}" name="points.{key}" type="number" min="0.0001"
                   max="1000000" step="0.0001" value="{escape(points)}" {described_by}required>'''
    if item.key == MENTOR_MONTHLY:
        score_fields = mentoring_fields(mentees, admin=admin)
        if admin:
            score_fields += points_input
        reason_label = '申请理由及指导内容'
    else:
        date_limits = 'min="0001-01-01" max="9999-12-31" ' if item.points_per_month is not None else ''
        required = ' required' if dates_required else ''
        date_fields = f'''{date_notice}
            <div class="credit-entry-dates">
              <div>
                <label for="start-{key}">开始日期</label>
                <input id="start-{key}" name="start.{key}" type="date" value="{escape(start)}"
                       {date_limits}{date_description}data-credit-start{required}>
              </div>
              <div>
                <label for="end-{key}">结束日期</label>
                <input id="end-{key}" name="end.{key}" type="date" value="{escape(end)}"
                       {date_limits}{date_description}data-credit-end{required}>
              </div>
            </div>'''
        score_fields = points_input
        if item.key == RECRUITMENT_INTERVIEW:
            score_fields = interview_fields(interview_names, admin=admin) + (points_input if admin else '')
        elif item.points_per_month is not None and not admin:
            score_fields = monthly_score_fields(item)
        elif item.key in MENTORED_PAPER_KEYS:
            score_fields = mentored_publication_fields(item.key, publications) + points_input
            reason_label = '申请理由及实际指导内容'
        score_fields = date_fields + score_fields
    return f'''<fieldset class="credit-basket-entry" data-credit-entry="{key}">
          <legend>{label}</legend>
          {guidance}
          <div class="credit-entry-fields">
            {score_fields}
            <label for="reason-{key}">{reason_label}</label>
            <textarea id="reason-{key}" name="reason.{key}" rows="3" maxlength="1000" required>{escape(reason)}</textarea>
            <button class="logout-button" type="button" data-credit-remove aria-label="移除 {label}" hidden>移除</button>
          </div>
        </fieldset>'''


def credit_catalog():
    groups = {}
    for item in CREDIT_ITEMS:
        label = escape(item.label)
        guidance = f'<p class="credit-item-rule">{escape(item.rule)}</p>' if item.rule else ''
        choice = f'''<li class="credit-choice">
            <div><strong>{label}</strong>{guidance}</div>
            <button class="logout-button credit-choice-add" type="button" data-credit-add="{escape(item.key)}"
                    aria-label="添加 {label}" hidden>添加</button>
            <template>{credit_item_fields(item)}</template>
          </li>'''
        groups.setdefault(item.group, []).append(choice)
    return ''.join(f'''<details class="credit-category">
          <summary>{escape(group)}</summary>
          <ul>{''.join(choices)}</ul>
        </details>''' for group, choices in groups.items())


def credit_draft(draft, item_keys=CREDIT_ITEMS_BY_KEY):
    items = {}
    for field, value in draft.items():
        kind, _, key = field.partition('.')
        if kind in {'start', 'end', 'points', 'reason'} and key in item_keys:
            items.setdefault(key, {})[kind] = value
    legacy = draft.get('item_key')
    if legacy in item_keys and legacy not in items:
        items[legacy] = {
            'start': draft.get('start_date', ''), 'end': draft.get('end_date', ''),
            'points': draft.get('requested_points', ''), 'reason': draft.get('reason', ''),
        }
    if any(field in draft for field in MENTEE_FIELDS):
        rows = list(zip_longest(*(draft.get(field, ()) for field in MENTEE_FIELDS), fillvalue=''))
        items.setdefault(MENTOR_MONTHLY, {})['mentees'] = rows[:MAX_MENTEES]
    if INTERVIEW_NAME_FIELD in draft:
        items.setdefault(RECRUITMENT_INTERVIEW, {})['interview_names'] = draft[INTERVIEW_NAME_FIELD][:MAX_INTERVIEW_NAMES]
    for key in MENTORED_PAPER_KEYS:
        columns = tuple(name for name, _, _ in paper_input_columns(key))
        if draft.keys() & columns:
            rows = list(zip_longest(*(draft.get(name, ()) for name in columns), fillvalue=''))
            items.setdefault(key, {})['publications'] = rows[:MAX_MENTORED_PUBLICATIONS]
    if draft.keys() & MENTORED_PUBLICATION_FIELDS:
        items.setdefault(MENTORED_PAPER, {}).setdefault('publications', (
            tuple(draft.get(field, '') for field in MENTORED_PUBLICATION_FIELDS),
        ))
    return items


def editable_credit_item(record):
    return CREDIT_ITEMS_BY_KEY.get(record.item_key) or CreditItem('legacy', '', request_item_label(record), '')


def credit_record_values(record):
    return {
        'points': number(record.requested_points), 'reason': record.reason,
        'start': record.start_date or '', 'end': record.end_date or '',
        'mentees': tuple((period.name, period.start_date, period.end_date) for period in record.mentee_periods),
        'interview_names': record.interview_names,
        'publications': [
            (paper.student_name, paper.title, paper.venue, paper.direction or '')
            if record.item_key == MENTORED_FRONTIER_PAPER else (paper.student_name, paper.title, paper.venue)
            for paper in record.mentored_publications
        ],
    }


def member_edit_content(record, draft=None):
    item = editable_credit_item(record)
    values = (credit_record_values(record) if draft is None
              else credit_draft(draft, (item.key,)).get(item.key, {}))
    return f'''<form class="credit-form credit-basket" action="/credits/edit" method="post" data-credit-editor>
      <input type="hidden" name="request_id" value="{record.id}">
      <input type="hidden" name="revision" value="{record.revision}">
      {credit_item_fields(item, **values)}
      <button class="logout-button credit-primary" type="submit">保存修改</button>
      <a href="/credits/history">取消并返回积分记录</a>
    </form>
    <script src="/credit-items.js" defer></script>'''


def history_row(record, approved_points, member):
    actual = '—' if approved_points is None else f'{number(approved_points)} 分'
    actions = request_delete(record, member=member) if member is not None else member_request_actions(record)
    if member is not None and record.coefficient is not None and not record.withdrawn_at:
        actions = f'<a href="/admin/credits/edit?id={record.id}">编辑审核结果</a>' + actions
    status = '已撤回' if record.withdrawn_at else request_status(approved_points)
    withdrawal = f'<dt>撤回时间</dt><dd>{time_tag(record.withdrawn_at)}</dd>' if record.withdrawn_at else ''
    return f'''<tr>
      <th scope="row">{escape(request_item_label(record))}</th>
      <td>{service_date_range(record.start_date, record.end_date)}</td>
      <td>{time_tag(record.submitted_at)}</td>
      <td class="credit-reason">{number(record.requested_points)} 分</td>
      <td class="credit-reason">{actual}</td>
      <td>{status}</td>
      <td><details>
        <summary>查看详情</summary>
        <dl class="credit-record">
          {request_item_details(record)}
          <dt>申请理由</dt><dd class="credit-reason">{escape(record.reason)}</dd>
          {review_details(record)}
          {withdrawal}
        </dl>
      </details>{actions}</td>
    </tr>'''


def request_history(records, heading, *, member=None):
    requests = [(record, record.approved_points) for record in records]
    total = sum_points(points for _, points in requests if points is not None)
    history = '<p class="document-summary">暂无申请记录。</p>'
    if requests:
        columns = ('积分事项', '服务日期', '申请时间', '申请积分', '实得积分', '状态', '说明与操作')
        headings = ''.join(f'<th scope="col">{column}</th>' for column in columns)
        rows = ''.join(history_row(record, points, member) for record, points in requests)
        history = f'''<div class="table-wrap credit-history-table" role="region" aria-labelledby="credit-history" tabindex="0">
        <table aria-labelledby="credit-history">
          <thead><tr>{headings}</tr></thead>
          <tbody>{rows}</tbody>
        </table>
      </div>'''
    return f'''<section class="credit-history" aria-labelledby="credit-history">
      <h2 id="credit-history">{escape(heading)}</h2>
      <p class="document-summary credit-reason">申请累计实得 {number(total)} 分。时间均为北京时间。</p>
      {history}
    </section>'''


def member_history(records):
    return request_history(records, '我的申请记录')


def admin_history(records, member):
    selected = (record for record in records if record.member_name == member)
    return ('<p><a href="/admin/credits#reviewed-credits">返回学生名单</a></p>'
            + request_history(selected, f'{member}的申请记录', member=member))


def member_content(records, token, draft):
    selected = credit_draft(draft)
    fields = ''.join(credit_item_fields(CREDIT_ITEMS_BY_KEY[key], **values) for key, values in selected.items())
    return f'''<section aria-labelledby="new-credit" data-credit-picker>
      <div class="credit-picker-heading">
        <h2 id="new-credit">新增积分</h2>
        <a href="#credit-basket" data-credit-basket-link{' hidden' if not selected else ''}>已选 <span data-credit-count>{len(selected)}</span> 项</a>
      </div>
      <p class="document-summary">按<a href="/#service-standards" target="_blank" rel="noopener">公共服务计分标准</a>逐项填写服务日期和理由，按表单提示填报积分。</p>
      <p class="document-summary">{MONTHLY_SCORE_NOTICE}{PROJECT_PARTICIPATION_LIMIT}</p>
      <p class="document-summary">同一时段的公共资源维护和组务轮值各计一次基础分。按次或按项申报时，请在理由中写明具体活动或成果，便于核对重复申请。</p>
      <noscript><p class="document-summary">启用 JavaScript 后可从列表添加或移除事项。</p></noscript>
      <p class="credit-picker-feedback" role="status" data-credit-feedback></p>
      <div class="credit-workspace">
        <div class="credit-catalog">
          <h3>积分事项</h3>
          {credit_catalog()}
        </div>
        <form id="credit-basket" class="credit-form credit-basket" action="/credits" method="post" aria-labelledby="credit-basket-title">
          <h3 id="credit-basket-title" tabindex="-1">本次申请</h3>
          <input type="hidden" name="request_token" value="{escape(token)}">
          <p class="document-summary" data-credit-empty{' hidden' if selected else ''}>展开分类并添加事项。</p>
          <div class="credit-entries" data-credit-entries>{fields}</div>
          <button class="logout-button credit-primary" type="submit"{' disabled' if not selected else ''}>提交申请</button>
        </form>
      </div>
    </section>
    <script src="/credit-items.js" defer></script>
    {member_history(records)}'''


def student_history_list(student_names, record_counts):
    names = sorted(record_counts.keys() | set(student_names))
    if not names:
        return '<p class="document-summary">暂无学生记录。</p>'
    links = []
    for name in names:
        query = escape(urlencode({'member': name}))
        links.append(f'''<li><a href="/admin/credits/history?{query}">
        <span>{escape(name)}</span><span class="credit-student-count">{record_counts[name]} 条</span>
      </a></li>''')
    return '<ul class="credit-student-list">' + ''.join(links) + '</ul>'


def review_form(record, draft):
    request_id = str(record.id)
    inputs = draft if draft.get('request_id') == request_id else {}
    coefficient = escape(inputs.get('coefficient', ''))
    reason = escape(inputs.get('reason', record.review_reason or ''))
    return f'''<form class="credit-form credit-review-form" action="/admin/credits/review" method="post">
          <input type="hidden" name="request_id" value="{request_id}">
          <input type="hidden" name="revision" value="{record.revision}">
          <label for="coefficient-{request_id}">审核系数</label>
          <input id="coefficient-{request_id}" name="coefficient" type="text" autocomplete="off"
                 pattern="{COEFFICIENT_PATTERN}" title="请输入非负数，例如 0、0.5 或 6/9。分母须大于 0"
                 spellcheck="false" aria-describedby="credit-review-guidance" value="{coefficient}" required>
          <label for="review-reason-{request_id}">审核理由（选填）</label>
          <textarea id="review-reason-{request_id}" name="reason" rows="3" maxlength="1000">{reason}</textarea>
          <button class="logout-button credit-primary" type="submit">确认审核</button>
        </form>'''


def edit_timestamp(value):
    local = datetime.fromisoformat(value).astimezone(BEIJING)
    return local.replace(tzinfo=None).isoformat(timespec='seconds')


def admin_review_edit_content(record, draft, student_names=()):
    query = escape(urlencode({'member': record.member_name}))
    original = editable_credit_item(record)
    selected = CREDIT_ITEMS_BY_KEY.get(draft.get('item_key'), original)
    members = sorted(set(student_names) | {record.member_name})
    member = draft.get('member_name', record.member_name)
    if member not in members:
        member = record.member_name
    member_options = ''.join(f'<option{" selected" if name == member else ""}>{escape(name)}</option>' for name in members)
    groups = {}
    templates = []
    record_values = credit_record_values(record)
    values = credit_draft(draft, (selected.key,)).get(selected.key, record_values)
    items = (*CREDIT_ITEMS, original) if original.key == 'legacy' else CREDIT_ITEMS
    base_values = {key: record_values[key] for key in ('points', 'reason', 'start', 'end')}
    dates_known = bool(record.start_date or record.end_date)
    for item in items:
        key = escape(item.key)
        label = escape(item.label)
        is_selected = item.key == selected.key
        groups.setdefault(item.group or '历史事项', []).append(
            f'<option value="{key}"{" selected" if is_selected else ""}>{label}</option>'
        )
        if not is_selected:
            original_type = item.key == original.key
            fields = credit_item_fields(item, **(record_values if original_type else base_values), admin=True,
                                        dates_required=dates_known or not original_type)
            templates.append(f'<template data-admin-credit-template="{key}">{fields}</template>')
    item_options = ''.join(f'<optgroup label="{escape(group)}">{"".join(options)}</optgroup>'
                           for group, options in groups.items())
    active_fields = credit_item_fields(selected, **values, admin=True,
                                       dates_required=dates_known or selected.key != original.key)
    submitted_at = escape(draft.get('submitted_at', edit_timestamp(record.submitted_at)))
    reviewed_at = escape(draft.get('reviewed_at', edit_timestamp(record.reviewed_at)))
    reviewed_by = escape(draft.get('reviewed_by', record.reviewed_by))
    direct = draft.get('score_mode') == 'approved_points'
    coefficient = escape(draft.get('coefficient', review_coefficient_text(record)))
    approved = escape(draft.get('approved_points', number(record.approved_points)))
    review_reason = escape(draft.get('reason', record.review_reason or ''))
    return f'''<p><a href="/admin/credits/history?{query}">返回学生积分记录</a></p>
      <form class="credit-form credit-basket" action="/admin/credits/edit" method="post" data-admin-credit-editor>
        <input type="hidden" name="request_id" value="{record.id}">
        <input type="hidden" name="revision" value="{record.revision}">
        <label for="credit-edit-member">申请人</label>
        <select id="credit-edit-member" name="member_name" required>{member_options}</select>
        <label for="credit-edit-submitted">申请时间（北京时间）</label>
        <input id="credit-edit-submitted" name="submitted_at" type="datetime-local" step="1" value="{submitted_at}" required>
        <label for="credit-edit-item">积分事项</label>
        <select id="credit-edit-item" name="item_key" data-admin-credit-item required>{item_options}</select>
        <div data-admin-credit-entry>{active_fields}</div>
        {''.join(templates)}
        <fieldset class="credit-basket-entry credit-entry-fields">
          <legend>审核结果</legend>
          <label><input type="radio" name="score_mode" value="coefficient"{'' if direct else ' checked'}> 按审核系数计算</label>
          <div data-review-score="coefficient"{' hidden' if direct else ''}>
            <label for="coefficient-{record.id}">审核系数</label>
            <input id="coefficient-{record.id}" name="coefficient" type="text" pattern="{COEFFICIENT_PATTERN}"
                   title="请输入非负数，例如 0、0.5 或 6/9" value="{coefficient}" required{' disabled' if direct else ''}>
          </div>
          <label><input type="radio" name="score_mode" value="approved_points"{' checked' if direct else ''}> 直接填写实得积分</label>
          <div data-review-score="approved_points"{'' if direct else ' hidden'}>
            <label for="credit-edit-approved">实得积分</label>
            <input id="credit-edit-approved" name="approved_points" type="text" pattern="{COEFFICIENT_PATTERN}"
                   title="请输入非负数，例如 0、0.5 或 6/9" value="{approved}" required{'' if direct else ' disabled'}>
          </div>
          <p class="credit-item-rule">当前实得积分为 {number(record.approved_points)} 分。直接填写实得积分时，系统会反算审核系数。</p>
          <label for="review-reason-{record.id}">审核理由（选填）</label>
          <textarea id="review-reason-{record.id}" name="reason" rows="3" maxlength="1000">{review_reason}</textarea>
          <label for="credit-edit-reviewer">审核人</label>
          <input id="credit-edit-reviewer" name="reviewed_by" type="text" maxlength="40" value="{reviewed_by}" required>
          <label for="credit-edit-reviewed">审核时间（北京时间）</label>
          <input id="credit-edit-reviewed" name="reviewed_at" type="datetime-local" step="1" value="{reviewed_at}" required>
        </fieldset>
        <button class="logout-button credit-primary" type="submit">保存审核结果</button>
      </form>
      <script src="/admin/credits/edit.js" defer></script>'''


def admin_content(records, draft, student_names=()):
    pending = []
    record_counts = Counter()
    for record in records:
        record_counts[record.member_name] += 1
        if not record.pending:
            continue
        pending.append(request_card(record, show_member=True, review_form=review_form(record, draft)))
    return f'''<p id="credit-review-guidance" class="document-summary">实得积分为申请积分乘以审核系数。系数可填非负数，例如 0.5 或 6/9。时间均为北京时间。</p>
    <section class="credit-history" aria-labelledby="pending-credits">
      <h2 id="pending-credits">待审核申请（{len(pending)}）</h2>
      {''.join(pending) or '<p class="document-summary">暂无待审核申请。</p>'}
    </section>
    <section class="credit-history" aria-labelledby="reviewed-credits">
      <h2 id="reviewed-credits">学生积分记录</h2>
      {student_history_list(student_names, record_counts)}
    </section>'''
