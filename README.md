DD2430: LLM Agent for DSC Analysis

A chat-based AI agent that helps scientists analyse raw Differential Scanning Calorimetry (DSC) data. The user uploads a DSC file and asks questions in natural language. Instead of estimating values by looking at the graph, the language model calls Python tools that compute exact results from the raw data, such as the melting point, the glass transition temperature or the enthalpy of fusion.

This project is developed in the course DD2430 Project Course in Data Science at KTH Royal Institute of Technology, in collaboration with AstraZeneca.

Features
Data upload and metadata
Upload DSC exports directly from the instrument: .csv, .txt, .tsv, .dat, .xlsx (.xls requires xlrd)
Automatic detection of the time, temperature and heat flow columns, converted to a standard format (see Data format)
Metadata (sample name, mass, heating rate, endotherm direction, units, crucible, purge gas…) is read from the file header. An optional <name>_metadata.csv file can complement it
If critical metadata is missing, a language model tries to read it from the header. These values are marked as unconfirmed until the user accepts them
The agent asks the user for missing or unconfirmed values before running analyses that depend on them. It never fills in "typical" values
Consistency checks, e.g. the heating rate in the metadata is compared with the rate fitted from the data
Analysis tools
Tool	What it does
plot_dsc	Plots heat flow against temperature (optionally a temperature range), so the model can "see" the curve
get_heat_flow_at_temperature	Heat flow at a given temperature
max_value_in_range / min_value_in_range	Maximum or minimum heat flow in a temperature range (to locate peaks)
melting_point_analysis	Extrapolated onset: intersection of a baseline fit and a fit of the peak's leading edge
glass_transition_analysis	Glass transition temperature (Tg) with the midpoint method
enthalpy_analysis	Enthalpy of the event (J/g) with two independent estimates: fit of the analytical DSC model of Ghanbari et al. (2023) and numerical integration with baseline correction
calculate_heating_rate / plot_heating_rate	Heating rate from a linear fit of temperature over time, with R²
calculator	Safe arithmetic (numexpr), so the model does not compute "in its head"
get_metadata / set_metadata	Read the experiment metadata and record values given by the user
dsc_file_status / select_dsc_file	List the uploaded files and choose which one to analyse
Stored results

Files, metadata and accepted analysis results are stored long-term, so earlier work can be reused:

Tool	What it does
save_analysis_results	Saves results the user has seen and accepted
search_files / search_results	Finds earlier files and results
load_file / get_run	Loads a stored file or analysis run
compare_results	Compares two files or runs, e.g. a new upload with a stored reference
request_delete_file / confirm_delete_file	Deletes a stored file in two steps: the user must confirm in a later message

If a file that was already uploaded is uploaded again, the stored copy and its saved results are reused.

The chat shows which tools the agent called and their results, so every answer can be checked.

Architecture
Frontend (Vue 3, port 5173)
        │  HTTP, streamed response
        ▼
Backend (FastAPI, port 8000)
        │
        ├──► Agent (LangChain) ──► LLM (Gemini 2.5 Flash on Google Cloud Vertex AI)
        │          │
        │          ▼
        │    Python analysis tools (NumPy, SciPy, pandas, Matplotlib)
        │
        ├──► PostgreSQL on Cloud SQL (files, metadata, analysis runs, thermal events)
        │    reached through the Cloud SQL Auth Proxy container
        │
        └──► Google Cloud Storage bucket (raw files, processed tables, plots, reports)

Raw data is not sent to the language model: the model only reaches the data through the tools.

Repository structure
Path	Content
backend/app/services/llm_service.py	Connection to the LLM, chat sessions and response streaming
backend/app/services/llm_tools.py	Analysis and metadata tools the agent can call
backend/app/services/llm_tools_results.py	Tools to save, search, compare and delete stored results
backend/app/services/dsc_parser.py	Reads instrument exports and converts them to the standard format
backend/app/services/metadata_extractor.py, llm_metadata.py	Metadata from the file header, with a language-model fallback
backend/app/services/ingest.py	Upload pipeline: parse, merge metadata sources, check, store
backend/app/services/gcs_storage.py, results_store.py	Cloud Storage and database access
backend/app/db/	Database models and schemas
backend/app/tools/	DSC reader and analysis algorithms (melting point, Tg, enthalpy, heating rate)
backend/app/routes/	API endpoints (/api/chat, /api/health)
backend/prompts/main.md	System prompt of the agent
frontend/	Chat interface (Vue 3 + TypeScript)
apps/calculate_by_hand.py	Desktop app to compute the melting point manually by selecting regions of the curve
docker-compose.yml	Starts the database proxy, backend and frontend together
Requirements
Docker Desktop
Access to the team's Google Cloud project. Ask a team member for:
the service account key
the project ID
the Cloud SQL connection name and database password
the name of the storage bucket

None of these, nor the data files, are stored in the repository.

Setup and running
Rename the Google Cloud service account key to service-account.json and place it in the backend/ folder.
Copy backend/.env.example to backend/.env and set GCP_PROJECT_ID.
Copy .env.example (in the repository root) to .env and fill in:
CLOUD_SQL_CONNECTION_NAME=<project>:<region>:<instance>
DB_PASSWORD=<database password>
GCS_BUCKET_NAME=<bucket name>
Start Docker Desktop (on Windows it must be running before the next step).
From the repository root, run:
bash
docker compose up --build
Open http://localhost:5173/ in your browser.
To stop the application:
bash
docker compose down

API documentation is available at http://localhost:8000/api/docs while the backend is running. To check the database connection, open http://localhost:8000/api/health/db: dsc_tables_ready should be true.

Note: the database tables (dsc_files, dsc_metadata, analysis_runs, thermal_events) must already exist in the Cloud SQL database. The repository does not yet include a script to create them.

Manual analysis app (optional)
bash
pip install -r backend/requirements.txt
python -m apps.calculate_by_hand

The app expects a CSV file with Temperature and HeatFlow columns.

Data format

Uploaded files are converted to a standard table:

Column	Description
time_min	Time since the start of the experiment (minutes). May be empty
temperature_C	Temperature (°C)
heat_flow_mW	Heat flow (mW, or per gram if the file is mass-normalized)

Units are stored in the metadata, not only in the column names, so values given in other units (e.g. K, °C/s, W/g) are converted.

Metadata can come from four sources, from lowest to highest priority: the language model reading the header, an optional <name>_metadata.csv, the file header, and the user. The source of each value is recorded.

An optional metadata file can be written as key,value rows or as one header row and one value row, for example:

sample_name,sample_mass,heating_rate,endothermic_direction
Acetazolamide,5.2 mg,10 C/min,down
Team
Polonia Ramírez
Alvin Westling
Kristijan Bilanović
Kristijan Šagovac
License

This project is licensed under the GNU Affero General Public License v3.0. See LICENSE.
