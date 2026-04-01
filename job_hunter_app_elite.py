
import os
import re
import html
import sqlite3
import requests
import streamlit as st
from pathlib import Path
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import List, Dict, Optional
from xml.etree import ElementTree as ET

try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None

try:
    from docx import Document
except Exception:
    Document = None


st.set_page_config(page_title="Amir Job Finder Elite", page_icon="💼", layout="wide")

REMOTIVE_URL = "https://remotive.com/api/remote-jobs"
ADZUNA_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
ARBEITNOW_URL = "https://www.arbeitnow.com/api/job-board-api"
DB_PATH = Path("job_finder_cache.db")

DEFAULT_SKILLS = [
    "sql server", "microsoft sql server", "database administration", "database administrator",
    "dba", "performance tuning", "query optimization", "indexing", "backup", "restore",
    "high availability", "mirroring", "replication", "always on", "azure", "windows server",
    "active directory", "vmware", "oracle", "oracle apex", "mysql", "ms access",
    "microsoft access", "access vba", "t-sql", "etl", "ssis", "ssrs", "power bi",
    "disaster recovery", "monitoring", "security", "vpn", "iis"
]

PROFILE_PRESETS = {
    "Amir - Remote DBA": {
        "search": "SQL Server DBA OR Database Administrator OR Database Engineer OR Microsoft Access",
        "keywords": "SQL, DBA, Database, Access, Azure, Performance, Oracle, High Availability, T-SQL",
        "remote_only": True,
        "region": "Global Remote"
    },
    "Amir - Gulf": {
        "search": "SQL Server DBA OR Database Administrator OR Infrastructure OR Oracle DBA",
        "keywords": "SQL, DBA, Database, Oracle, Azure, Windows Server, VMware, Hospitality",
        "remote_only": False,
        "region": "Gulf"
    },
    "Amir - Egypt": {
        "search": "SQL Server DBA OR Database Administrator OR IT Manager OR System Administrator",
        "keywords": "SQL, DBA, Database, Access, Azure, Oracle, Infrastructure, IT",
        "remote_only": False,
        "region": "Egypt"
    }
}


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS saved_jobs (
            url TEXT PRIMARY KEY,
            source TEXT,
            title TEXT,
            company TEXT,
            location TEXT,
            published_label TEXT,
            match_score INTEGER,
            saved_at TEXT
        )
    """)
    conn.commit()
    conn.close()


def save_jobs_to_db(jobs: List[Dict]):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    for j in jobs:
        cur.execute("""
            INSERT OR REPLACE INTO saved_jobs
            (url, source, title, company, location, published_label, match_score, saved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            j["url"], j["source"], j["title"], j["company"], j["location"],
            j["published_label"], j.get("match_score"),
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ))
    conn.commit()
    conn.close()


def load_saved_jobs() -> List[Dict]:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        SELECT source, title, company, location, published_label, match_score, url, saved_at
        FROM saved_jobs
        ORDER BY saved_at DESC
    """)
    rows = cur.fetchall()
    conn.close()
    jobs = []
    for r in rows:
        jobs.append({
            "source": r[0], "title": r[1], "company": r[2], "location": r[3],
            "published_label": r[4], "match_score": r[5], "url": r[6], "saved_at": r[7]
        })
    return jobs


def parse_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    value = value.strip()
    try:
        if value.endswith("Z"):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        return datetime.fromisoformat(value)
    except Exception:
        pass
    try:
        return parsedate_to_datetime(value)
    except Exception:
        return None


def within_days(dt: Optional[datetime], max_days: int) -> bool:
    if not dt:
        return False
    now = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt >= now - timedelta(days=max_days)


def normalize_job(
    *,
    source: str,
    title: str,
    company: str,
    location: str,
    url: str,
    published_at: Optional[datetime],
    tags: Optional[List[str]] = None,
    job_type: str = "",
    salary: str = "",
    description: str = "",
) -> Dict:
    return {
        "source": source,
        "title": title or "Untitled job",
        "company": company or "Unknown company",
        "location": location or "Not specified",
        "url": url,
        "published_at": published_at,
        "published_label": published_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if published_at else "Unknown",
        "tags": tags or [],
        "job_type": job_type or "",
        "salary": salary or "",
        "description": description or "",
        "match_score": None,
        "matched_skills": [],
        "missing_skills": [],
        "region_bucket": "",
    }


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_remotive(search: str, category: str) -> List[Dict]:
    params = {}
    if search:
        params["search"] = search
    if category and category != "Any":
        params["category"] = category.lower().replace(" ", "-")
    r = requests.get(REMOTIVE_URL, params=params, timeout=30)
    r.raise_for_status()
    payload = r.json()
    jobs = []
    for item in payload.get("jobs", []):
        jobs.append(
            normalize_job(
                source="Remotive",
                title=item.get("title", ""),
                company=item.get("company_name", ""),
                location=item.get("candidate_required_location", ""),
                url=item.get("url", ""),
                published_at=parse_dt(item.get("publication_date")),
                tags=item.get("tags", []) or [],
                job_type=item.get("job_type", ""),
                salary=item.get("salary", ""),
                description=item.get("description", ""),
            )
        )
    return jobs


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_adzuna(search: str, country: str, page_count: int = 2) -> List[Dict]:
    app_id = os.getenv("ADZUNA_APP_ID", "").strip()
    app_key = os.getenv("ADZUNA_APP_KEY", "").strip()
    if not app_id or not app_key:
        return []
    jobs = []
    for page in range(1, page_count + 1):
        params = {
            "app_id": app_id,
            "app_key": app_key,
            "results_per_page": 50,
            "what": search or "SQL DBA",
            "content-type": "application/json",
        }
        r = requests.get(ADZUNA_URL.format(country=country, page=page), params=params, timeout=30)
        r.raise_for_status()
        payload = r.json()
        for item in payload.get("results", []):
            salary = ""
            if item.get("salary_min") or item.get("salary_max"):
                salary = f"{item.get('salary_min', '')} - {item.get('salary_max', '')}".strip(" -")
            jobs.append(
                normalize_job(
                    source="Adzuna",
                    title=item.get("title", ""),
                    company=(item.get("company") or {}).get("display_name", ""),
                    location=(item.get("location") or {}).get("display_name", ""),
                    url=item.get("redirect_url", ""),
                    published_at=parse_dt(item.get("created")),
                    tags=[((item.get("category") or {}).get("label") or "").strip()] if (item.get("category") or {}).get("label") else [],
                    job_type=item.get("contract_type", "") or item.get("contract_time", ""),
                    salary=salary,
                    description=item.get("description", ""),
                )
            )
    return jobs


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_arbeitnow(search: str) -> List[Dict]:
    params = {}
    if search:
        params["search"] = search
    r = requests.get(ARBEITNOW_URL, params=params, timeout=30)
    r.raise_for_status()
    payload = r.json()
    raw_jobs = payload.get("data", payload if isinstance(payload, list) else [])
    jobs = []
    for item in raw_jobs:
        tags = []
        for key in ("tags", "job_types"):
            value = item.get(key) or []
            if isinstance(value, list):
                tags.extend([str(v) for v in value if v])
        jobs.append(
            normalize_job(
                source="Arbeitnow",
                title=item.get("title", ""),
                company=item.get("company_name", ""),
                location=item.get("location", ""),
                url=item.get("url", ""),
                published_at=parse_dt(item.get("created_at") or item.get("published_at")),
                tags=tags,
                job_type=", ".join(item.get("job_types", []) or []),
                description=item.get("description", ""),
            )
        )
    return jobs


def clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def dedupe_jobs(jobs: List[Dict]) -> List[Dict]:
    seen = set()
    output = []
    for job in jobs:
        key = ((job["title"] or "").lower().strip(), (job["company"] or "").lower().strip(), (job["url"] or "").lower().strip())
        if key in seen:
            continue
        seen.add(key)
        job["description"] = clean_text(job.get("description", ""))
        output.append(job)
    return output


def extract_text_from_upload(uploaded_file) -> str:
    if uploaded_file is None:
        return ""
    suffix = uploaded_file.name.lower().split(".")[-1]
    try:
        if suffix == "txt":
            return uploaded_file.read().decode("utf-8", errors="ignore")
        if suffix == "pdf" and PdfReader:
            reader = PdfReader(uploaded_file)
            return "\n".join([(page.extract_text() or "") for page in reader.pages])
        if suffix == "docx" and Document:
            doc = Document(uploaded_file)
            return "\n".join([p.text for p in doc.paragraphs])
    except Exception as e:
        return f"ERROR_READING_FILE: {e}"
    return ""


def extract_skills_from_cv(cv_text: str, manual_skills: str) -> List[str]:
    skills = set()
    text = cv_text.lower()
    for skill in DEFAULT_SKILLS:
        if skill in text:
            skills.add(skill)
    for item in manual_skills.split(","):
        item = item.strip().lower()
        if item:
            skills.add(item)
    return sorted(skills)


def detect_region_bucket(text_blob: str) -> str:
    text_blob = text_blob.lower()
    if any(x in text_blob for x in ["remote", "worldwide", "anywhere", "work from home"]):
        return "Global Remote"
    gulf_terms = ["saudi", "ksa", "riyadh", "jeddah", "uae", "dubai", "abu dhabi", "qatar", "doha", "kuwait", "oman", "bahrain"]
    if any(x in text_blob for x in gulf_terms):
        return "Gulf"
    egypt_terms = ["egypt", "cairo", "alexandria", "giza", "new cairo", "maadi", "nasr city"]
    if any(x in text_blob for x in egypt_terms):
        return "Egypt"
    return "Other"


def compute_match(job: Dict, cv_skills: List[str]) -> Dict:
    text = " ".join([
        job["title"], job["company"], job["location"], job["description"], " ".join(job["tags"]), job["job_type"]
    ]).lower()

    matched = [skill for skill in cv_skills if skill in text]

    title_bonus = 0
    for signal in ["sql", "database", "dba", "administrator", "access", "azure", "oracle", "performance", "it manager"]:
        if signal in job["title"].lower():
            title_bonus += 4

    seniority_bonus = 6 if any(x in text for x in ["senior", "lead", "architect", "manager", "director"]) else 0

    score = int((len(matched) / len(cv_skills)) * 80) if cv_skills else 0
    score += min(title_bonus + seniority_bonus, 20)
    score = max(0, min(score, 100))

    job["match_score"] = score
    job["matched_skills"] = matched[:10]
    job["missing_skills"] = [s for s in cv_skills if s not in matched][:8]
    job["region_bucket"] = detect_region_bucket(text)
    return job


def filter_jobs(jobs: List[Dict], max_days: int, remote_only: bool, keywords: List[str], region: str) -> List[Dict]:
    output = []
    for job in jobs:
        if job["published_at"] and not within_days(job["published_at"], max_days):
            continue
        text_blob = " ".join([job["title"], job["company"], job["location"], job["description"], " ".join(job["tags"])]).lower()
        if keywords and not any(k.lower() in text_blob for k in keywords):
            continue
        if remote_only and "remote" not in text_blob and "worldwide" not in text_blob and "anywhere" not in text_blob:
            continue
        bucket = detect_region_bucket(text_blob)
        if region != "All" and bucket != region:
            continue
        job["region_bucket"] = bucket
        output.append(job)
    return output


def sort_jobs(jobs: List[Dict], sort_by: str) -> List[Dict]:
    if sort_by == "Best CV Match":
        return sorted(jobs, key=lambda x: (x["match_score"] if x["match_score"] is not None else -1, x["published_at"] or datetime(1970,1,1,tzinfo=timezone.utc)), reverse=True)
    return sorted(jobs, key=lambda x: x["published_at"] or datetime(1970,1,1,tzinfo=timezone.utc), reverse=True)


def chip(text: str, bg="#eef2ff", color="#1e293b"):
    return f"<span style='display:inline-block;background:{bg};color:{color};padding:4px 10px;border-radius:999px;margin:4px 6px 0 0;font-size:12px;'>{html.escape(str(text))}</span>"


def score_badge(score: Optional[int]) -> str:
    if score is None:
        return ""
    if score >= 75:
        return chip(f"Match {score}%", "#dcfce7", "#166534")
    if score >= 50:
        return chip(f"Match {score}%", "#fef3c7", "#92400e")
    return chip(f"Match {score}%", "#fee2e2", "#991b1b")


def render_job(job: Dict):
    tags_html = ""
    for p in [job.get("job_type"), job.get("salary"), job.get("region_bucket")] + (job.get("tags") or [])[:5]:
        if p:
            tags_html += chip(p)

    matched_html = "".join(chip(s, "#dcfce7", "#166534") for s in job.get("matched_skills", [])[:5])
    st.markdown(f"""
    <div style="border:1px solid #e5e7eb;border-radius:18px;padding:16px 18px;margin-bottom:14px;background:#ffffff;">
        <div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start;">
            <div style="flex:1;">
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                    <div style="font-size:21px;font-weight:700;line-height:1.3;">{html.escape(job["title"])}</div>
                    {score_badge(job.get("match_score"))}
                </div>
                <div style="margin-top:6px;color:#334155;">
                    <b>{html.escape(job["company"])}</b> · {html.escape(job["location"])}
                </div>
                <div style="margin-top:8px;color:#64748b;font-size:13px;">
                    Source: {html.escape(job["source"])} · Published: {html.escape(job["published_label"])}
                </div>
                <div style="margin-top:10px;">{tags_html}</div>
                {"<div style='margin-top:12px;'><b>Matched skills:</b><br>" + matched_html + "</div>" if matched_html else ""}
            </div>
            <div style="white-space:nowrap;">
                <a href="{html.escape(job["url"])}" target="_blank" style="text-decoration:none;">
                    <button style="background:#111827;color:white;border:none;padding:10px 16px;border-radius:12px;cursor:pointer;">Open Job</button>
                </a>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)


init_db()

st.title("💼 Amir Job Finder Elite")
st.caption("Recent jobs + direct blocks + CV match + region filters + save results locally.")

preset = st.selectbox("Quick preset", list(PROFILE_PRESETS.keys()), index=0)
preset_data = PROFILE_PRESETS[preset]

with st.sidebar:
    st.header("Main Filters")
    search_text = st.text_input("Main search", value=preset_data["search"])
    keywords_csv = st.text_input("Extra keywords", value=preset_data["keywords"])
    max_days = st.slider("Recent jobs in last X days", 1, 30, 7)
    remote_only = st.checkbox("Remote only", value=preset_data["remote_only"])
    region = st.selectbox("Region focus", ["All", "Global Remote", "Gulf", "Egypt", "Other"], index=["All", "Global Remote", "Gulf", "Egypt", "Other"].index(preset_data["region"]))
    sort_by = st.selectbox("Sort by", ["Best CV Match", "Newest First"], index=0)

    st.subheader("Sources")
    use_remotive = st.checkbox("Remotive", value=True)
    use_adzuna = st.checkbox("Adzuna (needs API keys)", value=False)
    use_arbeitnow = st.checkbox("Arbeitnow", value=True)
    remotive_category = st.selectbox("Remotive category", ["Any", "Software Development", "DevOps / Sysadmin", "Data", "QA", "Product", "All Others"], index=0)
    adzuna_country = st.selectbox("Adzuna country", ["gb", "us", "de", "ca", "fr", "nl", "au", "sg"], index=0)

    st.markdown("---")
    st.subheader("CV Match")
    uploaded_cv = st.file_uploader("Upload CV", type=["pdf", "docx", "txt"])
    manual_skills = st.text_area(
        "Skills",
        value="SQL Server, Microsoft Access, Azure, Performance Tuning, High Availability, Backup, Restore, Oracle, Windows Server, VMware, Hospitality Systems",
        height=120,
    )

search_keywords = [x.strip() for x in keywords_csv.split(",") if x.strip()]
cv_text = extract_text_from_upload(uploaded_cv)
cv_skills = extract_skills_from_cv(cv_text if not str(cv_text).startswith("ERROR_READING_FILE") else "", manual_skills)

all_jobs = []
errors = []

with st.spinner("Searching jobs..."):
    if use_remotive:
        try:
            all_jobs.extend(fetch_remotive(search_text, remotive_category))
        except Exception as e:
            errors.append(f"Remotive error: {e}")
    if use_adzuna:
        try:
            all_jobs.extend(fetch_adzuna(search_text, adzuna_country))
        except Exception as e:
            errors.append(f"Adzuna error: {e}")
    if use_arbeitnow:
        try:
            all_jobs.extend(fetch_arbeitnow(search_text))
        except Exception as e:
            errors.append(f"Arbeitnow error: {e}")

all_jobs = dedupe_jobs(all_jobs)
jobs = filter_jobs(all_jobs, max_days, remote_only, search_keywords, region)
jobs = [compute_match(j, cv_skills) for j in jobs]
jobs = sort_jobs(jobs, sort_by)

c1, c2, c3, c4 = st.columns(4)
c1.metric("Collected jobs", len(all_jobs))
c2.metric("After filters", len(jobs))
c3.metric("Detected CV skills", len(cv_skills))
c4.metric("Saved jobs", len(load_saved_jobs()))

if errors:
    for err in errors:
        st.warning(err)

tab1, tab2, tab3, tab4 = st.tabs(["Job Cards", "Top Matches", "Saved Jobs", "Export"])

with tab1:
    left, right = st.columns([1, 1])
    with left:
        if st.button("Save current results locally"):
            save_jobs_to_db(jobs)
            st.success("Current results saved.")
    with right:
        st.write("")
    if not jobs:
        st.info("No jobs matched the current filters.")
    else:
        for job in jobs:
            render_job(job)

with tab2:
    top = jobs[:15]
    if not top:
        st.info("No top matches yet.")
    for job in top:
        st.markdown(f"**{job['title']}** — {job['company']} — {job['region_bucket']} — Match {job['match_score']}%")
        st.markdown(f"[Open Job]({job['url']})")
        st.markdown("---")

with tab3:
    saved = load_saved_jobs()
    if not saved:
        st.info("No saved jobs yet.")
    else:
        for job in saved:
            st.markdown(f"**{job['title']}** — {job['company']} — Match {job['match_score']}%")
            st.caption(f"Saved at: {job['saved_at']} | Published: {job['published_label']} | Source: {job['source']}")
            st.markdown(f"[Open Job]({job['url']})")
            st.markdown("---")

with tab4:
    import csv
    from io import StringIO
    csv_buffer = StringIO()
    writer = csv.writer(csv_buffer)
    writer.writerow(["source","title","company","location","published_at","region","match_score","url"])
    for j in jobs:
        writer.writerow([j["source"], j["title"], j["company"], j["location"], j["published_label"], j["region_bucket"], j["match_score"], j["url"]])

    st.download_button(
        "Download CSV",
        data=csv_buffer.getvalue().encode("utf-8"),
        file_name="amir_jobs_elite.csv",
        mime="text/csv",
    )

st.markdown("---")
st.markdown("""
**New in Elite**
- Quick presets: Remote / Gulf / Egypt
- Region filter
- Save results locally with SQLite
- Saved jobs page
- Better profile targeting for your market
""")
