from dataclasses import dataclass


@dataclass(frozen=True)
class CreditItem:
    key: str
    group: str
    label: str
    rule: str
    participation_mode: str | None = None
    date_notice: str = ''
    points_per_month: int | None = None
    required_months: int | None = None


PROJECTS = '组内项目参与'
PAPER_PUBLICATION = '论文发表加分'
PAPER_PUBLICATION_ANCHOR = 'paper-publication-credits'
CAMPUS_ONLINE = '校内或线上'
OFFLINE = '线下'
PROJECT_PARTICIPATION_LIMIT = '同一成员在服务日期重叠时，最多计一项线下项目参与积分和一项校内或线上项目参与积分。'
MONTHLY_SCORE_NOTICE = ('按月自动计分的事项根据起止日期计算完整月数，起止当天均计入。'
                        '不足一个月的部分舍去，申请积分为完整月数乘以月度标准。')
RESOURCES = '公共资源维护'
MENTORING = '新人培训'
MENTOR_MONTHLY = 'mentor-monthly'
RECRUITMENT_INTERVIEW = 'recruitment-interview'
MENTORED_PAPER = 'mentored-paper'
MENTORED_FRONTIER_PAPER = 'mentored-frontier-paper'
MENTORED_PAPER_KEYS = (MENTORED_PAPER, MENTORED_FRONTIER_PAPER)
ACADEMIC = '学术活动'
APPLICATIONS = '项目申请材料撰写'
OUTREACH = '宣传与资源获取'
OPERATIONS = '组务轮值与运行协调'

RESOURCE_POINTS_PER_MONTH = 2
RESOURCE_RATE = f'每人参考基础分 {RESOURCE_POINTS_PER_MONTH} 分/月。请填写分工和实际维护内容。'
OPERATIONS_RATE = '每人参考基础分 4 分/月。请填写轮值月份、分工和实际服务内容。'
OUTREACH_RATE = '2–5 分/项。请填写完成的事项、成果和申请分值依据。'
CAMPUS_PROJECT_RULE = '请填写组内项目、实际工作量和交付成果。'
OFFSITE_PROJECT_RULE = '须关联组内项目。请填写项目名称和参与内容。'
OFFSITE_ACADEMIC_RULE = '校外实习期间申报时，须关联组内具体项目并围绕该项目研究，自由投稿不计分。'
CAMPUS_ACADEMIC_RULE = '原则上面向校内成员，主要按论文投稿或发表成果评价。' + OFFSITE_ACADEMIC_RULE
ANNUAL_SUBMISSION_OVERLAP_NOTICE = '起止日期当天均计入。计分后，与该时段重叠的其他校内或线上项目参与积分不能再叠加。'
RECOMMENDED_INTERNSHIP_RULE = '适用于导师推荐但不关联组内项目的线下实习。请填写实习单位、地点和导师推荐情况。'


def monthly_project(key, label, points, rule, mode, *, date_notice='', required_months=None):
    return CreditItem(key, PROJECTS, label, f'{points} 分/月。{rule}', mode,
                      date_notice=date_notice, points_per_month=points, required_months=required_months)


# 对应课题组管理细则的各类服务评分细则及服务范围总览。
CREDIT_ITEMS = (
    monthly_project('engineering-campus-online', '工程项目 · 校内或线上', 6, CAMPUS_PROJECT_RULE, CAMPUS_ONLINE),
    monthly_project('engineering-city-offsite', '工程项目 · 同城校外线下', 8, OFFSITE_PROJECT_RULE, OFFLINE),
    monthly_project('engineering-away', '工程项目 · 异地线下', 10, OFFSITE_PROJECT_RULE, OFFLINE),
    monthly_project('mixed-campus-online', '混合项目 · 校内或线上', 4, CAMPUS_PROJECT_RULE, CAMPUS_ONLINE),
    monthly_project('mixed-city-offsite', '混合项目 · 同城校外线下', 6, OFFSITE_PROJECT_RULE, OFFLINE),
    monthly_project('mixed-away', '混合项目 · 异地线下', 8, OFFSITE_PROJECT_RULE, OFFLINE),
    monthly_project('academic-campus-online', '学术项目 · 校内或线上', 2, CAMPUS_ACADEMIC_RULE, CAMPUS_ONLINE,
                    date_notice=('若按年度投稿折算 10 个有效参与月，请改选「战略方向年度投稿折算」，并仔细填写对应的开始和结束日期。'
                                 + ANNUAL_SUBMISSION_OVERLAP_NOTICE)),
    monthly_project('academic-city-offsite', '学术项目 · 同城校外线下', 4, OFFSITE_PROJECT_RULE, OFFLINE),
    monthly_project('academic-away', '学术项目 · 异地线下', 6, OFFSITE_PROJECT_RULE, OFFLINE),
    monthly_project('recommended-internship-city', '导师推荐线下实习 · 同城', 2, RECOMMENDED_INTERNSHIP_RULE, OFFLINE),
    monthly_project('recommended-internship-away', '导师推荐线下实习 · 异地', 4, RECOMMENDED_INTERNSHIP_RULE, OFFLINE),
    monthly_project('academic-strategy-submission', '校内或线上学术项目 · 战略方向年度投稿折算', 2,
                    '原则上适用于校内成员。每年投稿至少 1 篇属于课题组主要战略发展方向的 CCF-A 类或同等认可度论文，'
                    '可计入 10 个有效参与月。'
                    f'{OFFSITE_ACADEMIC_RULE}请填写论文题目、投稿信息及所关联的组内项目（如适用）。', CAMPUS_ONLINE,
                    date_notice='请仔细填写开始和结束日期，明确本次折算的 10 个有效参与月。' + ANNUAL_SUBMISSION_OVERLAP_NOTICE,
                    required_months=10),
    CreditItem('engineering-delivery', PROJECTS, '线上工程项目 · 成果满足项目指标或结题',
               '交付物能用于完成线上工程项目指标或结题，在项目参与分之外另加 30 分。请填写交付物及对应指标。'),
    CreditItem('project-final-bonus', PROJECTS, '项目最终奖励',
               '按项目分工、实际贡献、论文发表情况和项目完成度评定。请填写项目名称、实际贡献和申请依据。'),
    CreditItem('academic-strategy-publication', PAPER_PUBLICATION, '战略方向论文发表 · 标准分',
               '每发表 1 篇属于课题组主要战略发展方向的 CCF-A 类或同等认可度论文，计标准分 10 分。'
               '请填写论文题目、发表信息和所属方向。'),
    CreditItem('mixed-publication', PAPER_PUBLICATION, '线上混合项目 · 论文满足项目指标或结题',
               '参与线上混合项目时发表 CCF-A 类或同等认可度论文，且可用于完成项目指标或结题，另加 10 分，与标准分叠加。'
               '请填写论文和对应项目指标。'),
    CreditItem('frontier-publication', PAPER_PUBLICATION, '前沿重要方向论文发表 · 额外奖励',
               '在课题组当前布局较少的前沿重要方向发表论文，另加 10 分，与标准分叠加。请填写论文和对应前沿方向。'),
    CreditItem('publication-extra-credit', PAPER_PUBLICATION, '学术论文额外加分',
               '按论文价值、影响力或投入评定，可与标准分叠加。参考分值为 Spotlight 5 分、Oral 10 分、'
               'SAC Highlight Award 或同等级 15 分、Best Paper 候选或 Best Student Paper 20 分、Best Paper 30 分。'
               '请填写所获荣誉或其他申请依据。'),
    CreditItem('maintain-servers', RESOURCES, '组内服务器和账号管理',
               f'{RESOURCE_RATE}负责组内 A100 服务器的岗位需在校内。', points_per_month=RESOURCE_POINTS_PER_MONTH),
    CreditItem('maintain-computing-center', RESOURCES, '学校计算中心相关事宜',
               f'{RESOURCE_RATE}该分工可在线上开展。', points_per_month=RESOURCE_POINTS_PER_MONTH),
    CreditItem('maintain-equipment', RESOURCES, '共享设备、电脑、机械臂及公用耗材',
               f'{RESOURCE_RATE}管理组内电脑和机械臂的岗位需在校内。', points_per_month=RESOURCE_POINTS_PER_MONTH),
    CreditItem('maintain-shared-materials', RESOURCES, '共享代码、数据、文档和操作手册', RESOURCE_RATE,
               points_per_month=RESOURCE_POINTS_PER_MONTH),
    CreditItem(MENTOR_MONTHLY, MENTORING, '带教本科生或研零生',
               '每带教 1 人计 0.5 分/月。担任 mentor 需至少发表 1 篇 CCF-A 类或同等认可度论文，'
               '原则上每周与所带学生开会并及时回应问题。请逐人填写姓名和带教起止日期，带教月数向上取整后自动计分。'),
    CreditItem(RECRUITMENT_INTERVIEW, MENTORING, '面试有意向进组的学生',
               '每面试 1 人次计 0.5 分，原则上每次至少半小时。每人次填写一行姓名，系统自动汇总积分。'),
    CreditItem(MENTORED_PAPER, MENTORING, '带教发表 CCF-A 类或相当认可度论文',
               '10 分/篇。可逐篇填写学生姓名、论文标题和会议或期刊，请在申请理由中说明实际指导内容。'
               '团队带教积分由 mentor 团队商议分配。'),
    CreditItem(MENTORED_FRONTIER_PAPER, MENTORING, '带教发表前沿重要方向论文',
               '20 分/篇。可逐篇填写学生姓名、论文标题、会议或期刊和对应前沿方向，请在申请理由中说明实际指导内容。'
               '团队带教积分由 mentor 团队商议分配。'),
    CreditItem('lecture-setup', ACADEMIC, '专家讲座设备调试与准备', '1 分/次'),
    CreditItem('lecture-attendance', ACADEMIC, '全程参加课题组邀请的专家讲座', '0.5 分/次'),
    CreditItem('expert-pickup', ACADEMIC, '专家接待 · 机场或火车站接至酒店', '1 分/次'),
    CreditItem('expert-hosting', ACADEMIC, '专家接待 · 较长时间的接待活动', '3 分/天'),
    CreditItem('event-organizing-short', ACADEMIC, '组织组会或学术活动 · 不超过 3 小时', '1 分/次'),
    CreditItem('event-organizing-day', ACADEMIC, '组织组会或学术活动 · 按天', '3 分/天'),
    CreditItem('project-proposal', APPLICATIONS, '参与项目申请材料撰写、整理或统稿',
               '根据工作量和投入时间计 3–20 分，参考 3 分/天。请填写具体分工及工作天数。'),
    CreditItem('homepage-maintenance', OUTREACH, '组内主页维护', OUTREACH_RATE),
    CreditItem('research-publicity', OUTREACH, '成果报道或招生介绍', OUTREACH_RATE),
    CreditItem('collaboration-demo', OUTREACH, '合作展示或演示材料', OUTREACH_RATE),
    CreditItem('industry-partnership', OUTREACH, '由学生发起的校企合作项目',
               '项目总经费 X 万元对应 X 分/项。请填写项目名称、本人角色和项目总经费。'),
    CreditItem('operations-rota', OPERATIONS, '组务轮值或排班协调', OPERATIONS_RATE),
    CreditItem('operations-expenses', OPERATIONS, '财务报销和发票整理', OPERATIONS_RATE),
    CreditItem('operations-procurement', OPERATIONS, '公共采购或招标', OPERATIONS_RATE),
    CreditItem('operations-signatures', OPERATIONS, '文件签署管理与对接', OPERATIONS_RATE),
    CreditItem('operations-activity-coordination', OPERATIONS, '组内活动安排组织与人员通知',
               '参考 3 分/月。请填写负责的活动安排、人员通知和对应月份。'),
    CreditItem('other', '未列明事项', '其他', '请说明具体事项和申请积分的依据'),
)

CREDIT_ITEMS_BY_KEY = {item.key: item for item in CREDIT_ITEMS}
