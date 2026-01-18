# Initiative Tracker

A Streamlit app to track JIRA initiative progress, team assignments, and identify unassigned work.

## Features

- **Completion Summary by Priority** - View % completion breakdown (Done/In Progress/To Do) for each priority level
- **Team Participants** - List of assignees with completion rates and drill-down on individual assignments
- **Unassigned Highlights** - Identify JIRAs that need assignment

## Setup

### 1. Create Virtual Environment

```bash
cd /Users/ahusain/initiative-tracker
python3 -m venv venv
source venv/bin/activate
```

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

### 3. Get JIRA API Token

1. Go to https://id.atlassian.com/manage-profile/security/api-tokens
2. Click "Create API token"
3. Copy the generated token

## Running the App

```bash
source venv/bin/activate
streamlit run app.py
```

The app will open at http://localhost:8501

## Usage

1. Enter your JIRA email and API token in the sidebar
2. Enter an initiative JIRA key (e.g., `FDBCORE-19391`)
3. Click "Track Initiative"

## Requirements

- Python 3.8+
- JIRA Cloud account with API access
- Network access to snowflakecomputing.atlassian.net
