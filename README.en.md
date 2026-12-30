# AI-GCP · Clinical trial review workbench

[![CI](https://github.com/thirttyyy/AI-GCP/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/thirttyyy/AI-GCP/actions/workflows/ci.yml)　[中文首页](README.md) · [Walkthrough](docs/demo.md) · [Architecture](docs/architecture.md) · [Contributing](CONTRIBUTING.md) · [MIT](LICENSE)

A study participant came in on time. **How did their ECG still miss the visit window?** In our synthetic trial, the participant arrived on December 21. The protocol allowed two days on either side. The ECG was performed on December 25, two days after the window closed.

AI-GCP is an open-source prototype for exploring Good Clinical Practice (GCP) workflows. It puts findings beside the records that triggered them. A coordinator checks the evidence, a data manager reviews the wording, and the application verifies the resulting query by reading it back from a simulated electronic data capture system. You can try the entire sequence without an API key.

![Three rule findings alongside the electronic case report form, lab results and progress note](docs/images/visit-qc.png)

> [!IMPORTANT]
> Local development with fictional data only. Anyone with access can switch roles. Signatures, clinical systems and reporting are simulated. Keep the application on loopback. Do not enter real participant information, make clinical decisions or use it for regulatory submissions.

## Quick start

With Docker and Compose 2.24 or newer, run the following commands.

```sh
git clone https://github.com/thirttyyy/AI-GCP.git
cd AI-GCP
docker compose up -d --build --wait
```

Open the [workbench](http://127.0.0.1:8088/). A fresh database includes three studies, eight demo identities, 14 fictional participants and 84 visits. Run `docker compose down` to stop the demo and retain the data volume.

For Python 3.12 development, create a virtual environment in the cloned repository with `python -m venv .venv`. Activate it with `source .venv/bin/activate` on Linux or macOS, or `.\.venv\Scripts\Activate.ps1` in Windows PowerShell. No frontend build is required.

```sh
python -m pip install -r requirements.txt
python -m uvicorn app.web.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

The Python server listens at [127.0.0.1 on port 8000](http://127.0.0.1:8000/) and uses its own SQLite database.

## Try a two-person review

The interface is in Chinese. Use the labels below to follow the example.

1. As **王CRC** (coordinator), go to **研究 → GCP-2026-001 → 访视与 eCRF**. Find **S007 · 访视 3** and select **规则质控**. Dates shift when you first seed the database.
2. Expect three findings. The ECG is outside the window. ALT exceeds twice the upper limit of normal with no clinical significance assessment after 48 hours. AST is also abnormal and lacks an assessment.
3. Open the ECG proposal, choose **确认并提交**, check the acknowledgement, then select **以电子签名确认**. The proposal is now awaiting a second role.
4. Switch to **赵DM** (data manager) and open the proposal under **我的待办**. Choose **签发并写入 EDC** and confirm. The proposal shows **已核验** (verified). The new query shows **待回复** (awaiting a response). Inspect the history in **质控与稽查**.

![A verified proposal, supporting evidence and the two approval stages](docs/images/approval.png)

## What else can I explore?

- **Study startup** · Load the nine synthetic GT-417 documents, spot inconsistencies and missing materials, and follow the review tracks through activation.
- **Safety reporting** · Compare an initial serious adverse event report with the coordinator's revision and the investigator's signed version. Only the principal investigator fills in medical judgments.
- **Audit evidence** · Search the events visible to each role. With a model configured, answers can cite event IDs for review.

The [illustrated Chinese walkthrough](docs/demo.md) covers these workflows. To try an OpenAI-compatible Chat Completions endpoint, copy [.env.example](.env.example) to `.env`, set `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_REVIEW_MODEL`, and restart. Relevant text and records will be sent to that provider. The optional model can extract passages and draft text. Human reviewers remain responsible for every decision.

## Help us improve a workflow

Describe a false positive with synthetic inputs, add a boundary test to [visit QC](tests/test_qc.py), or improve keyboard navigation in the [browser modules](app/web/static/js). Include the acting role, input, expected outcome and observed behavior in a [bug report](https://github.com/thirttyyy/AI-GCP/issues/new?template=bug_report.yml) or [feature proposal](https://github.com/thirttyyy/AI-GCP/issues/new?template=feature.yml). Follow the [security policy](SECURITY.md) for private reports.

From the activated environment, run `python -m unittest discover -s tests -v`. After staging changes, run `python scripts/check_release.py` and review the diff and screenshots for private data. See [CONTRIBUTING.md](CONTRIBUTING.md) for suggested first contributions.

Released under the [MIT license](LICENSE). Parts of the model client and text processing code were adapted from allMessAI. Source acknowledgements are preserved in the code.
