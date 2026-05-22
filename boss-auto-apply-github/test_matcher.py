from jd_matcher import should_apply

test_jobs = [
    {"title": "产品增长经理", "jd": "负责用户增长体系建设，AB测试，数据分析，有裂变增长经验优先，3-5年经验"},
    {"title": "媒介投放主管", "jd": "负责信息流广告投放，ROI优化，素材策划，有百万级投放预算管理经验"},
    {"title": "卫浴产品经理", "jd": "负责卫浴产品规划，需求分析，C端用户研究，项目管理"},
    {"title": "Java后端开发", "jd": "Spring Cloud微服务、Redis、Kafka"},
    {"title": "产品经理", "jd": "10年以上经验，分布式架构设计"},
    {"title": "高级产品经理", "jd": ""},
    {"title": "投放策略产品经理", "jd": "负责广告投放策略设计，ROI优化，用户增长，数据分析，A/B测试"},
]

for j in test_jobs:
    go, s, r = should_apply(j)
    print(f"[{'投' if go else '跳'}] {s:3d} {j['title'][:20]:20s} | {r}")
