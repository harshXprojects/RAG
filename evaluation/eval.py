"""Retrieval and answer evaluation for the RAG pipeline."""
import math
import sys
from pathlib import Path

from dotenv import load_dotenv
from litellm import completion
from pydantic import BaseModel, Field

# Make `Pipeline` importable no matter where the script is launched from
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from Pipeline.answer import MODEL, answer_question, fetch_context, openai_api_key  # noqa: E402
from evaluation.test import TestQuestion, load_tests  # noqa: E402

load_dotenv(override=True)


class RetrievalEval(BaseModel):
    """Evaluation metrics for retrieval."""

    mrr: float = Field(description="Mean Reciprocal Rank over keywords (0-1)")
    ndcg: float = Field(description="Normalized DCG over keywords (0-1)")
    keywords_found: int = Field(description="Keywords found in the retrieved chunks")
    total_keywords: int = Field(description="Total keywords evaluated")
    keyword_coverage: float = Field(description="Percentage of keywords found (0-100)")


class AnswerEval(BaseModel):
    """LLM-as-a-judge evaluation of an answer."""

    feedback: str = Field(description="Concise feedback comparing the answer to the reference")
    accuracy: float = Field(description="1-5: factual correctness vs. the reference; 1 wrong, 5 perfect")
    completeness: float = Field(description="1-5: covers all information in the reference; 1 misses it, 5 complete")
    relevance: float = Field(description="1-5: answers only what was asked; 1 off-topic, 5 fully on point")


def calculate_mrr(keyword: str, retrieved_docs: list) -> float:
    """Reciprocal rank of the first chunk containing the keyword (case-insensitive)."""
    kw = keyword.lower()
    for rank, doc in enumerate(retrieved_docs, start=1):
        if kw in doc.page_content.lower():
            return 1.0 / rank
    return 0.0


def calculate_dcg(relevances: list[int], k: int) -> float:
    return sum(rel / math.log2(i + 2) for i, rel in enumerate(relevances[:k]))


def calculate_ndcg(keyword: str, retrieved_docs: list, k: int = 10) -> float:
    """Binary-relevance nDCG: a chunk is relevant if it contains the keyword."""
    kw = keyword.lower()
    relevances = [1 if kw in doc.page_content.lower() else 0 for doc in retrieved_docs[:k]]
    dcg = calculate_dcg(relevances, k)
    idcg = calculate_dcg(sorted(relevances, reverse=True), k)
    return dcg / idcg if idcg > 0 else 0.0


def evaluate_retrieval(test: TestQuestion, k: int = 10) -> RetrievalEval:
    retrieved_docs = fetch_context(test.question)[:k]
    keywords = test.keywords
    mrr_scores = [calculate_mrr(kw, retrieved_docs) for kw in keywords]
    ndcg_scores = [calculate_ndcg(kw, retrieved_docs, k) for kw in keywords]
    found = sum(1 for s in mrr_scores if s > 0)
    total = len(keywords)
    return RetrievalEval(
        mrr=sum(mrr_scores) / total if total else 0.0,
        ndcg=sum(ndcg_scores) / total if total else 0.0,
        keywords_found=found,
        total_keywords=total,
        keyword_coverage=(found / total * 100) if total else 0.0,
    )


def evaluate_answer(test: TestQuestion) -> tuple[AnswerEval, str, list]:
    """Generate an answer with the RAG system and grade it with an LLM judge."""
    generated_answer, retrieved_docs = answer_question(test.question)

    judge_messages = [
        {
            "role": "system",
            "content": "You are an expert evaluator assessing the quality of answers. "
            "Evaluate the generated answer by comparing it to the reference answer. "
            "Only give 5/5 scores for perfect answers.",
        },
        {
            "role": "user",
            "content": f"""Question:
{test.question}

Generated Answer:
{generated_answer}

Reference Answer:
{test.reference_answer}

Evaluate the generated answer on accuracy, completeness and relevance (1-5 each).
If the generated answer says it doesn't know but the reference has the answer, accuracy must be 1.""",
        },
    ]
    response = completion(
        model=MODEL,
        messages=judge_messages,
        response_format=AnswerEval,
        base_url="https://api.airouter.in/v1",
        api_key=openai_api_key,
    )
    answer_eval = AnswerEval.model_validate_json(response.choices[0].message.content)
    return answer_eval, generated_answer, retrieved_docs


def evaluate_all_retrieval():
    """Yield (test, result, progress_fraction) for each test."""
    tests = load_tests()
    for index, test in enumerate(tests):
        yield test, evaluate_retrieval(test), (index + 1) / len(tests)


def evaluate_all_answers():
    """Yield (test, result, progress_fraction) for each test."""
    tests = load_tests()
    for index, test in enumerate(tests):
        result = evaluate_answer(test)[0]
        yield test, result, (index + 1) / len(tests)


def run_cli(test_number: int):
    """Evaluate one test by index: python -m evaluation.eval 0"""
    tests = load_tests()
    if not 0 <= test_number < len(tests):
        print(f"Test number must be between 0 and {len(tests) - 1}")
        return
    test = tests[test_number]
    print(f"Question: {test.question}\nCategory: {test.category}")
    print("Retrieval:", evaluate_retrieval(test).model_dump())
    answer_eval, answer, _ = evaluate_answer(test)
    print("Answer:", answer)
    print("Judge:", answer_eval.model_dump())


if __name__ == "__main__":
    run_cli(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
