import sys, os
os.chdir(r"C:\Users\17293\Desktop\boss-auto-apply")
sys.path.insert(0, ".")
from ai_reply import call_hermes, ai_generate, should_use_ai
print("should_use_ai(greeting):", should_use_ai("greeting"))
r = call_hermes("用一句话说你是AI助手", timeout=30)
print("call_hermes result:", r)
r2 = ai_generate("greeting", [], {"title": "Java后端", "company": "测试公司", "jd": "需要Spring Boot Redis经验", "salary": "20K", "tags": ["Spring Boot","Redis"]})
print("ai_generate greeting:", r2)
