"""Conservative, deterministic extraction from the published title and description.

Keywords indicate mentions, not necessarily mandatory requirements. Missing
or conflicting scalar values stay unknown. No CV, LLM or network is used.
"""

from __future__ import annotations

import re
import unicodedata


# Canonical labels and aliases. The initial vocabulary targets data, analytics
# and applied AI roles and can be extended without changing the JSON schema.
TECHNOLOGIES = {
    "Airflow": r"(?:apache\s+)?airflow",
    "Apache Spark": r"(?:apache\s+)?spark",
    "AWS": r"aws|amazon web services",
    "Azure": r"(?:microsoft\s+)?azure",
    "BigQuery": r"(?:google\s+)?big\s*query",
    "Databricks": r"databricks",
    "Dataiku": r"dataiku",
    "dbt": r"dbt(?:\s+(?:core|cloud))?",
    "Docker": r"docker",
    "DynamoDB": r"dynamodb",
    "Git": r"git",
    "GitHub Actions": r"github\s+actions",
    "GitLab": r"gitlab",
    "Google Cloud": r"gcp|google cloud(?: platform)?",
    "Hadoop": r"(?:apache\s+)?hadoop",
    "Hugging Face": r"hugging\s*face",
    "Kafka": r"(?:apache\s+)?kafka",
    "Kubernetes": r"kubernetes|k8s",
    "LangChain": r"lang\s*chain",
    "LangGraph": r"lang\s*graph",
    "Microsoft Fabric": r"microsoft\s+fabric|ms\s+fabric",
    "MLflow": r"mlflow",
    "MongoDB": r"mongodb",
    "MySQL": r"mysql",
    "OpenAI Agents SDK": r"openai\s+agents\s+sdk",
    "Oracle Database": r"oracle\s+database",
    "pandas": r"pandas",
    "PostgreSQL": r"postgres(?:ql)?",
    "Power BI": r"power\s*bi",
    "PySpark": r"pyspark",
    "PyTorch": r"pytorch",
    "Redis": r"redis",
    "scikit-learn": r"scikit[-\s]learn|sklearn",
    "Snowflake": r"snowflake",
    "Tableau": r"tableau(?:\s+(?:desktop|server|cloud))",
    "TensorFlow": r"tensorflow",
    "Terraform": r"terraform",
    "Vertex AI": r"vertex\s+ai",
}

PROGRAMMING_LANGUAGES = {
    "Bash": r"bash",
    "C#": r"c#|c sharp",
    "C++": r"c\+\+",
    "DAX": r"dax",
    "Go": r"golang|go\s+programming",
    "Java": r"java",
    "JavaScript": r"javascript",
    "Python": r"python",
    "R": r"r\s+programming|r\s+language|langage\s+r",
    "Rust": r"rust",
    "Scala": r"scala",
    "SQL": r"sql",
    "TypeScript": r"typescript",
}

SKILLS = {
    "Agentic AI": r"agentic\s+ai|ia\s+agentique",
    "CI/CD": r"ci\s*/\s*cd|continuous integration and delivery",
    "Data Engineering": r"data engineering|ingenierie des donnees",
    "Data Governance": r"data governance|gouvernance des donnees",
    "Data Modeling": r"data modell?ing|dimensional modell?ing|modelisation des donnees",
    "Data Orchestration": r"data orchestration|pipeline orchestration|orchestration des pipelines",
    "Data Quality": r"data quality|qualite des donnees",
    "Data Visualization": r"data visuali[sz]ation|visualisation des donnees",
    "Data Warehousing": r"data warehous(?:e|ing)|entrepot de donnees",
    "ELT": r"elt",
    "ETL": r"etl",
    "FinOps": r"finops",
    "Generative AI": r"generative\s+ai|genai|ia\s+generative",
    "LLMs": r"llms?|large language models?",
    "Machine Learning": r"machine learning|apprentissage automatique",
    "MLOps": r"mlops",
    "RAG": r"rag|retrieval[-\s]augmented generation",
    "REST APIs": r"rest(?:ful)?\s+apis?|apis?\s+rest",
    "Vector Search": r"vector search|recherche vectorielle",
}

SENIORITY = {
    "Junior": r"junior|jr\.?",
    "Mid": r"mid[-\s]level|intermediate|confirme(?:e)?",
    "Senior": r"senior|sr\.?",
    "Lead": r"lead",
    "Staff": r"staff",
    "Principal": r"principal",
    "Manager": r"manager",
    "Director": r"director|directeur|directrice",
}

_EXPERIENCE = re.compile(
    r"(?<![\w.])(?P<minimum>\d{1,2})(?:\s*[-–—]\s*\d{1,2}|\s+(?:to|a)\s+\d{1,2})?"
    r"\s*\+?\s*(?:years?\s+(?:of\s+)?(?:(?:relevant|professional|work|industry|hands-on)\s+){0,3}experience"
    r"|ans?\s+d['’]\s*experience)\b"
)
_MAXIMUM = re.compile(r"(?:up\s+to|at\s+most|less\s+than|maximum(?:\s+of)?|jusqu['’]a|moins\s+de)\s*$")
_REMOTE_NEGATION = re.compile(
    r"\b(?:no|not|without)\s+(?:a\s+)?(?:fully\s+)?remote(?:\s+(?:work|position|role))?"
    r"|\bremote\s+work\s+(?:is\s+)?not\s+(?:available|allowed)"
    r"|\b(?:sans|pas\s+de|aucun)\s+teletravail"
)


def _normalize(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))


def _mentions(text: str, vocabulary: dict[str, str]) -> list[str] | None:
    labels = [label for label, aliases in vocabulary.items()
              if re.search(rf"(?<!\w)(?:{aliases})(?!\w)", text)]
    return sorted(labels, key=str.casefold) or None


def _unique(values: list | set | None):
    return next(iter(values)) if values and len(values) == 1 else None


def _minimum_experience(text: str) -> int | None:
    values = {int(match["minimum"]) for match in _EXPERIENCE.finditer(text)
              if not _MAXIMUM.search(text[:match.start()])}
    return _unique(values)


def _remote_policy(title: str, text: str) -> str | None:
    # An explicit negation is not evidence of remote work. Require an actual
    # arrangement phrase rather than incidental mentions of remote technology.
    text = _REMOTE_NEGATION.sub("", text)
    title = _REMOTE_NEGATION.sub("", title)
    policies = set()
    for label, pattern in {
        "Hybrid": r"\b(?:hybrid\s+(?:work|role|position|schedule|model)|(?:work|working)\s+hybrid|(?:travail|poste|mode|organisation)\s+hybride)\b",
        "Remote": r"\b(?:fully\s+remote|100\s*%\s*(?:remote|teletravail)|remote\s+(?:work|role|position)|full\s+remote)\b",
        "On-site": r"\b(?:on[- ]?site\s+(?:work|role|position)|work\s+on[- ]?site|in[- ]office|en\s+presentiel|sur\s+site)\b",
    }.items():
        if re.search(pattern, text):
            policies.add(label)
    # Standalone title suffixes such as "(Hybrid)" and "- Remote".
    suffixes = {"Hybrid": "hybrid|hybride", "Remote": "remote", "On-site": "on[- ]?site"}
    for label, pattern in suffixes.items():
        if re.search(rf"(?:\(|\[|\s[-–—]\s)(?:{pattern})[)\]]?\s*$", title):
            policies.add(label)
    return _unique(policies)


def extract_metadata(title: str, description: str) -> dict:
    """Return all enrichment fields for every normalized posting."""
    normalized_title = _normalize(title)
    text = normalized_title + "\n" + _normalize(description)
    return {
        "technologies": _mentions(text, TECHNOLOGIES),
        "programming_languages": _mentions(text, PROGRAMMING_LANGUAGES),
        "skills": _mentions(text, SKILLS),
        "seniority": _unique(_mentions(normalized_title, SENIORITY)),
        "experience_years_min": _minimum_experience(text),
        "remote_policy": _remote_policy(normalized_title, text),
    }
