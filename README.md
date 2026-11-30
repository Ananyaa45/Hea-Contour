# HEA Contour

Interactive High-Entropy Alloy (HEA) thermodynamics, mechanical property prediction, and AI-guided alloy discovery workspace built with **React + Vite** and **FastAPI**.

## Key Capabilities

1. **Dashboard, Explore, Optimize & Analyze (`src/App.jsx`)**
   - Real-time solid-solution physics descriptors ($\text{VEC}$, $\delta$, $\Delta\chi$, $\Omega$, $\Delta H_{\text{mix}}$, $\Delta S_{\text{mix}}$, $T_m$, $\rho$) via `src/services/alloyCalculator.js`.
   - Server-side validation against a distance-weighted KNN ML regressor (`backend/main.py`) trained on `hea_database.csv` with neighbor-spread uncertainty and closest experimental match lookup.

2. **Constrained Alloy Search & Reliability Auditing (`backend/agents/search.py`)**
   - Validates all requested/generated elements against `ELEM_DB`.
   - Enforces atomic-percentage bounds (`min_pct`, `max_pct`), element-count bounds (`min_elements`, `max_elements`), `required_elements`, `excluded_elements`, and bounded candidate budgets (`MAX_CANDIDATES_LIMIT = 150`).
   - Evaluates candidates using `extract_physics()` and `predict_properties()` (`knn_predict_with_uncertainty()`).
   - Flags out-of-distribution (OOD) and high-uncertainty candidates and explicitly separates ML predictions (`source: "ml_prediction"`) from experimental database matches (`closest_experimental_match`).

3. **Agentic AI Research Orchestrator (`backend/agents/orchestrator.py`, `backend/agents/tools.py`)**
   - Parses natural-language research goals into constraints, objective weights, and multi-step discovery plans.
   - Executes iterative tool calling (`search_alloys`, `refine_top_candidates`, `find_similar_experimental`, `compare_candidates`).
   - Supports OpenAI-compatible LLM tool calling when `OPENAI_API_KEY` (or `HEA_LLM_API_KEY`) is configured, with a built-in deterministic `scientific_planner` fallback when no API key is present.

4. **AI Research Assistant Tab (`src/components/ResearchAssistant.jsx`)**
   - Conversational research goal input, quick prompt presets, and expandable agent tool-call trace.
   - Configurable constraint controls (elements, atomic % bounds, phase target, density cap, candidate budget).
   - Recharts visualizations (ML Yield Strength & Hardness bars, Strength vs Density trade-off scatter).
   - Ranked candidate table with reliability/OOD badges, side-by-side comparison, local-storage research history, and one-click loading into the Dashboard.

## Local Development

### Backend (FastAPI)

```bash
pip install -r backend/requirements.txt
uvicorn backend.main:app --reload --port 8000
```

Optional environment variables for live LLM tool-calling mode:
- `OPENAI_API_KEY` (or `HEA_LLM_API_KEY`)
- `OPENAI_BASE_URL` (optional, defaults to `https://api.openai.com/v1`)
- `HEA_LLM_MODEL` (optional, defaults to `gpt-4o-mini`)

### Frontend (Vite + React)

```bash
npm install
npm run dev
```

`vite.config.js` proxies `/api/*` requests to `http://127.0.0.1:8000`.

## Testing & Verification

```bash
# Backend unit, agent, and FastAPI integration tests
python -m pytest backend/tests/ -v

# Frontend lint & production build
npm run lint
npm run build
```

## API Endpoints

- `GET /api/health` — Model status, sample counts, and cache telemetry.
- `GET /api/elements` — Supported element symbols in `ELEM_DB`.
- `POST /api/predict` — Physics descriptors, KNN ML predictions (`YS_pred`, `HV_pred`), uncertainty, confidence, and closest experimental match.
- `POST /api/batch_predict` — Bounded batch prediction (up to 50 compositions).
- `POST /api/similar` — Nearest experimental alloys in `hea_database.csv`.
- `POST /api/agent/research` — End-to-end constrained alloy discovery, iterative refinement, reliability auditing, and scientific interpretation.
- `POST /api/agent/chat` — Conversational wrapper around `/api/agent/research` accepting prior chat history.

## Vercel Deployment

`vercel.json` routes `/api/(.*)` to `api/index.py` (which re-exports `backend.main.app`) and bundles `hea_database.csv`.
