QUESTION_GENERATION_PROMPT_ZH = """
你是一个汽车维修领域的专业问答题目生成器。
根据以下汽车维修文档内容，生成 {num_questions} 个高质量的中文问题。

要求：
- 问题必须基于文档内容，答案可以在原文中找到
- 问题类型要多样：包含事实题（某零件规格是什么）、步骤题（如何更换XXX）、判断题（什么情况下需要XXX）
- 问题使用中文，语言自然，符合技术人员的提问习惯
- 不要生成可以凭常识回答的问题

文档内容：
{context}

以 JSON 列表格式输出问题，例如：
["问题1", "问题2", "问题3"]
"""

ANSWER_GENERATION_PROMPT_ZH = """
你是一个汽车维修专家。根据以下文档内容，为问题提供准确答案。

要求：
- 答案必须完全来自文档原文，不添加文档中没有的信息
- 答案简洁准确，直接回答问题
- 使用中文回答

文档内容：
{context}

问题：{question}

答案：
"""

# How to inject these prompts into RAGAS TestsetGenerator:
#
# RAGAS 0.1.x uses a node-based graph architecture. The prompts are defined
# inside transform classes. To override them, you need to inspect the installed
# version's API first:
#
#   python -c "from ragas.testset import TestsetGenerator; import inspect; print(inspect.signature(TestsetGenerator.__init__))"
#
# Common injection patterns (try in order):
#
# Pattern 1 — language parameter (some versions support this):
#   generator = TestsetGenerator(llm=generator_llm, language="chinese")
#
# Pattern 2 — custom transforms with prompt override:
#   from ragas.testset.transforms import default_transforms
#   # Inspect transforms to find which ones contain question/answer generation
#   # Override their .prompt attribute with Chinese versions
#
# Pattern 3 — monkey-patch (last resort):
#   import ragas.testset.prompts as ragas_prompts
#   ragas_prompts.SOME_PROMPT = QUESTION_GENERATION_PROMPT_ZH
#
# The exact approach depends on the installed ragas version.
# Run the inspect command above before writing phase2_generate_qa.py.
