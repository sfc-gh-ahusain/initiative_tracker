import streamlit as st
import requests
from requests.auth import HTTPBasicAuth
import pandas as pd
import json
import os
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from pathlib import Path
from datetime import datetime
import logging
from functools import lru_cache

DEBUG = os.getenv("DEBUG", "").lower() in ("1", "true")

if DEBUG:
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s - %(levelname)s - %(message)s")
else:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

def debug_log(msg, *args):
    if DEBUG:
        logger.debug(msg, *args)

st.set_page_config(page_title="Initiative Tracker", page_icon="📊", layout="wide")

JIRA_BASE_URL = "https://snowflakecomputing.atlassian.net"
CONFIG_FILE = Path.home() / ".initiative-tracker-config.json"
STORY_POINTS_FIELDS = ["customfield_10004", "customfield_10002", "Story Points", "Story points"]

def load_saved_credentials():
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r") as f:
                return json.load(f)
        except:
            pass
    return {}

def save_credentials(email, token, smtp_config=None, slack_config=None):
    data = {"email": email, "token": token}
    if smtp_config:
        data["smtp"] = smtp_config
    if slack_config:
        data["slack"] = slack_config
    existing = load_saved_credentials()
    existing.update(data)
    with open(CONFIG_FILE, "w") as f:
        json.dump(existing, f)
    os.chmod(CONFIG_FILE, 0o600)

def clear_credentials():
    if CONFIG_FILE.exists():
        CONFIG_FILE.unlink()

def get_jira_auth():
    email = st.session_state.get("jira_email", "")
    api_token = st.session_state.get("jira_token", "")
    if email and api_token:
        return HTTPBasicAuth(email, api_token)
    return None

def fetch_issue(issue_key, auth, expand=False):
    debug_log("Fetching issue: %s", issue_key)
    url = f"{JIRA_BASE_URL}/rest/api/3/issue/{issue_key}"
    if expand:
        url += "?expand=names"
    response = requests.get(url, auth=auth)
    debug_log("Issue %s response: %d", issue_key, response.status_code)
    if response.status_code == 200:
        return response.json()
    return None

def search_jql(jql, auth, fields=None, max_results=200):
    debug_log("JQL search: %s", jql)
    url = f"{JIRA_BASE_URL}/rest/api/3/search/jql"
    if fields is None:
        fields = ["summary", "status", "assignee", "priority", "issuetype", "created", "updated",
                  "customfield_10004", "customfield_10002"]
    
    all_issues = []
    start_at = 0
    
    while True:
        payload = {
            "jql": jql,
            "maxResults": min(100, max_results - len(all_issues)),
            "fields": fields
        }
        if start_at > 0:
            payload["startAt"] = start_at
        
        response = requests.post(url, auth=auth, json=payload)
        if response.status_code != 200:
            return all_issues, response.status_code
        
        data = response.json()
        issues = data.get("issues", [])
        all_issues.extend(issues)
        
        if len(issues) < 100 or len(all_issues) >= max_results:
            break
        start_at += len(issues)
    
    debug_log("JQL returned %d issues", len(all_issues))
    return all_issues, 200

def fetch_children(issue_key, auth):
    queries = [
        f"parent = {issue_key}",
        f"'Epic Link' = {issue_key}",
        f"'Parent Link' = {issue_key}",
    ]
    
    all_issues = []
    seen_keys = set()
    seen_keys.add(issue_key)
    
    for jql in queries:
        issues, status = search_jql(jql, auth)
        if status == 200:
            for issue in issues:
                if issue["key"] not in seen_keys:
                    seen_keys.add(issue["key"])
                    all_issues.append(issue)
    
    return all_issues

def get_story_points(fields):
    for field in STORY_POINTS_FIELDS:
        if field in fields and fields[field] is not None:
            try:
                return float(fields[field])
            except (ValueError, TypeError):
                pass
    return 1.0

def get_status_category(status):
    if not status:
        return "To Do"
    category = status.get("statusCategory", {}).get("name", "")
    if category == "Done":
        return "Done"
    elif category == "In Progress":
        return "In Progress"
    return "To Do"

def load_initiative_data(initiative_key, auth):
    parent_issue = fetch_issue(initiative_key, auth)
    if not parent_issue:
        return None, None, f"Could not fetch issue {initiative_key}"
    
    linked_issues = fetch_children(initiative_key, auth)
    if not linked_issues:
        return parent_issue, [], None
    
    issues_data = []
    for issue in linked_issues:
        fields = issue["fields"]
        assignee = fields.get("assignee")
        priority = fields.get("priority")
        status = fields.get("status", {})
        story_points = get_story_points(fields)
        status_category = get_status_category(status)
        
        issues_data.append({
            "Key": issue["key"],
            "Summary": fields.get("summary", ""),
            "Status": status.get("name", "Unknown"),
            "Status Category": status_category,
            "Priority": priority.get("name", "None") if priority else "None",
            "Assignee": assignee.get("displayName", "Unassigned") if assignee else "Unassigned",
            "Assignee Email": assignee.get("emailAddress", "") if assignee else "",
            "Type": fields.get("issuetype", {}).get("name", ""),
            "Story Points": story_points,
            "Link": f"{JIRA_BASE_URL}/browse/{issue['key']}"
        })
    
    return parent_issue, issues_data, None

def generate_report_summary(parent_issue, issues_data, initiative_key, format_type="text"):
    if not issues_data:
        return f"No child issues found for {initiative_key}."
    
    df = pd.DataFrame(issues_data)
    
    total_points = df["Story Points"].sum()
    done_points = df[df["Status Category"] == "Done"]["Story Points"].sum()
    weighted_pct = (done_points / total_points * 100) if total_points > 0 else 0
    
    total_issues = len(df)
    done_issues = len(df[df["Status Category"] == "Done"])
    in_progress_issues = len(df[df["Status Category"] == "In Progress"])
    issue_pct = (done_issues / total_issues * 100) if total_issues > 0 else 0
    unassigned_count = len(df[(df["Assignee"] == "Unassigned") & (df["Status Category"] != "Done")])
    
    summary_title = f"{initiative_key}: {parent_issue['fields']['summary']}"
    jira_link = f"{JIRA_BASE_URL}/browse/{initiative_key}"
    
    priority_order = ["Critical", "Highest", "High", "Medium", "Low", "Lowest", "None"]
    priorities = sorted(df["Priority"].unique(), key=lambda x: priority_order.index(x) if x in priority_order else 999)
    
    priority_data = []
    for priority in priorities:
        priority_df = df[df["Priority"] == priority]
        total = len(priority_df)
        done = len(priority_df[priority_df["Status Category"] == "Done"])
        pts = priority_df["Story Points"].sum()
        done_pts = priority_df[priority_df["Status Category"] == "Done"]["Story Points"].sum()
        pct = (done_pts / pts * 100) if pts > 0 else 0
        priority_data.append({"name": priority, "done": done, "total": total, "pct": pct})
    
    participants = df[df["Assignee"] != "Unassigned"].groupby("Assignee").agg({
        "Key": "count",
        "Status Category": lambda x: (x == "Done").sum()
    }).reset_index()
    participants.columns = ["Name", "Issues", "Completed"]
    participants = participants.sort_values("Issues", ascending=False)
    
    unassigned_issues = df[(df["Assignee"] == "Unassigned") & (df["Status Category"] != "Done")][["Key", "Summary"]].to_dict("records") if unassigned_count > 0 else []
    
    if format_type == "html":
        return _generate_html_report(
            summary_title, weighted_pct, issue_pct, done_issues, total_issues,
            in_progress_issues, unassigned_count, priority_data, participants,
            unassigned_issues, jira_link, initiative_key
        )
    elif format_type == "slack":
        return _generate_slack_report(
            summary_title, weighted_pct, issue_pct, done_issues, total_issues,
            in_progress_issues, unassigned_count, priority_data, participants,
            unassigned_issues, jira_link, initiative_key
        )
    else:
        return _generate_text_report(
            summary_title, weighted_pct, issue_pct, done_issues, total_issues,
            in_progress_issues, unassigned_count, priority_data, participants,
            unassigned_issues, jira_link
        )


def _generate_text_report(summary_title, weighted_pct, issue_pct, done_issues, total_issues,
                          in_progress_issues, unassigned_count, priority_data, participants,
                          unassigned_issues, jira_link):
    lines = [
        f"📊 Initiative Tracker Report",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"",
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"📋 {summary_title}",
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"",
        f"📈 COMPLETION SUMMARY",
        f"   • Progress (weighted): {weighted_pct:.0f}%",
        f"   • Progress (by count): {issue_pct:.0f}% ({done_issues}/{total_issues})",
        f"   • In Progress: {in_progress_issues}",
        f"   • Unassigned: {unassigned_count}",
        f"",
        "📊 BY PRIORITY"
    ]
    
    for p in priority_data:
        lines.append(f"   • {p['name']}: {p['done']}/{p['total']} done ({p['pct']:.0f}%)")
    
    lines.append("")
    lines.append("👥 PARTICIPANTS")
    for _, row in participants.iterrows():
        pct = (row["Completed"] / row["Issues"] * 100)
        lines.append(f"   • {row['Name']}: {row['Completed']}/{row['Issues']} ({pct:.0f}%)")
    
    if unassigned_issues:
        lines.append("")
        lines.append("⚠️ UNASSIGNED ISSUES")
        for issue in unassigned_issues:
            summary = issue['Summary'][:50] + '...' if len(issue['Summary']) > 50 else issue['Summary']
            lines.append(f"   • {issue['Key']}: {summary}")
    
    lines.append("")
    lines.append(f"🔗 View in JIRA: {jira_link}")
    
    return "\n".join(lines)


def _generate_html_report(summary_title, weighted_pct, issue_pct, done_issues, total_issues,
                          in_progress_issues, unassigned_count, priority_data, participants,
                          unassigned_issues, jira_link, initiative_key):
    progress_color = "#22c55e" if weighted_pct >= 75 else "#eab308" if weighted_pct >= 50 else "#ef4444"
    
    priority_rows = ""
    for p in priority_data:
        bar_color = "#22c55e" if p['pct'] >= 75 else "#eab308" if p['pct'] >= 50 else "#ef4444"
        priority_rows += f"""
        <tr>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb;">{p['name']}</td>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb; text-align: center;">{p['done']}/{p['total']}</td>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb; width: 150px;">
                <div style="background: #e5e7eb; border-radius: 4px; height: 20px; overflow: hidden;">
                    <div style="background: {bar_color}; width: {p['pct']:.0f}%; height: 100%;"></div>
                </div>
            </td>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb; text-align: right;">{p['pct']:.0f}%</td>
        </tr>"""
    
    participant_rows = ""
    for _, row in participants.iterrows():
        pct = (row["Completed"] / row["Issues"] * 100)
        bar_color = "#22c55e" if pct >= 75 else "#eab308" if pct >= 50 else "#3b82f6"
        participant_rows += f"""
        <tr>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb;">{row['Name']}</td>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb; text-align: center;">{int(row['Completed'])}/{int(row['Issues'])}</td>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb; width: 150px;">
                <div style="background: #e5e7eb; border-radius: 4px; height: 20px; overflow: hidden;">
                    <div style="background: {bar_color}; width: {pct:.0f}%; height: 100%;"></div>
                </div>
            </td>
            <td style="padding: 8px; border-bottom: 1px solid #e5e7eb; text-align: right;">{pct:.0f}%</td>
        </tr>"""
    
    unassigned_section = ""
    if unassigned_issues:
        unassigned_items = "".join([
            f'<li style="margin: 4px 0;"><a href="{JIRA_BASE_URL}/browse/{i["Key"]}" style="color: #2563eb;">{i["Key"]}</a>: {i["Summary"][:60]}...</li>'
            for i in unassigned_issues[:10]
        ])
        unassigned_section = f"""
        <div style="background: #fef3c7; border-left: 4px solid #f59e0b; padding: 12px; margin: 20px 0; border-radius: 4px;">
            <h3 style="margin: 0 0 10px 0; color: #92400e;">⚠️ Unassigned Issues ({unassigned_count})</h3>
            <ul style="margin: 0; padding-left: 20px;">{unassigned_items}</ul>
        </div>"""
    
    html = f"""
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"></head>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 700px; margin: 0 auto; padding: 20px; background: #f9fafb;">
        <div style="background: white; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.1); overflow: hidden;">
            <div style="background: linear-gradient(135deg, #1e40af, #3b82f6); color: white; padding: 24px;">
                <h1 style="margin: 0; font-size: 20px;">📊 Initiative Tracker Report</h1>
                <p style="margin: 8px 0 0 0; opacity: 0.9; font-size: 14px;">Generated: {datetime.now().strftime('%B %d, %Y at %H:%M')}</p>
            </div>
            
            <div style="padding: 24px;">
                <h2 style="margin: 0 0 20px 0; color: #1f2937;">{summary_title}</h2>
                
                <div style="display: flex; gap: 12px; margin-bottom: 24px; flex-wrap: wrap;">
                    <div style="flex: 1; min-width: 140px; background: #f0fdf4; border-radius: 8px; padding: 16px; text-align: center;">
                        <div style="font-size: 28px; font-weight: bold; color: {progress_color};">{weighted_pct:.0f}%</div>
                        <div style="color: #166534; font-size: 12px;">Weighted Progress</div>
                    </div>
                    <div style="flex: 1; min-width: 140px; background: #eff6ff; border-radius: 8px; padding: 16px; text-align: center;">
                        <div style="font-size: 28px; font-weight: bold; color: #1d4ed8;">{done_issues}/{total_issues}</div>
                        <div style="color: #1e40af; font-size: 12px;">Issues Complete ({issue_pct:.0f}%)</div>
                    </div>
                    <div style="flex: 1; min-width: 140px; background: #fefce8; border-radius: 8px; padding: 16px; text-align: center;">
                        <div style="font-size: 28px; font-weight: bold; color: #ca8a04;">{in_progress_issues}</div>
                        <div style="color: #854d0e; font-size: 12px;">In Progress</div>
                    </div>
                    <div style="flex: 1; min-width: 140px; background: {'#fef2f2' if unassigned_count > 0 else '#f9fafb'}; border-radius: 8px; padding: 16px; text-align: center;">
                        <div style="font-size: 28px; font-weight: bold; color: {'#dc2626' if unassigned_count > 0 else '#6b7280'};">{unassigned_count}</div>
                        <div style="color: {'#991b1b' if unassigned_count > 0 else '#6b7280'}; font-size: 12px;">Unassigned</div>
                    </div>
                </div>
                
                <h3 style="margin: 24px 0 12px 0; color: #374151; border-bottom: 2px solid #e5e7eb; padding-bottom: 8px;">📊 By Priority</h3>
                <table style="width: 100%; border-collapse: collapse;">
                    <thead>
                        <tr style="background: #f9fafb;">
                            <th style="padding: 10px 8px; text-align: left; color: #6b7280; font-weight: 600;">Priority</th>
                            <th style="padding: 10px 8px; text-align: center; color: #6b7280; font-weight: 600;">Done/Total</th>
                            <th style="padding: 10px 8px; text-align: left; color: #6b7280; font-weight: 600;">Progress</th>
                            <th style="padding: 10px 8px; text-align: right; color: #6b7280; font-weight: 600;">%</th>
                        </tr>
                    </thead>
                    <tbody>{priority_rows}</tbody>
                </table>
                
                <h3 style="margin: 24px 0 12px 0; color: #374151; border-bottom: 2px solid #e5e7eb; padding-bottom: 8px;">👥 Participants</h3>
                <table style="width: 100%; border-collapse: collapse;">
                    <thead>
                        <tr style="background: #f9fafb;">
                            <th style="padding: 10px 8px; text-align: left; color: #6b7280; font-weight: 600;">Name</th>
                            <th style="padding: 10px 8px; text-align: center; color: #6b7280; font-weight: 600;">Done/Total</th>
                            <th style="padding: 10px 8px; text-align: left; color: #6b7280; font-weight: 600;">Progress</th>
                            <th style="padding: 10px 8px; text-align: right; color: #6b7280; font-weight: 600;">%</th>
                        </tr>
                    </thead>
                    <tbody>{participant_rows}</tbody>
                </table>
                
                {unassigned_section}
                
                <div style="margin-top: 24px; text-align: center;">
                    <a href="{jira_link}" style="display: inline-block; background: #1e40af; color: white; padding: 12px 24px; border-radius: 6px; text-decoration: none; font-weight: 500;">🔗 View in JIRA</a>
                </div>
            </div>
            
            <div style="background: #f9fafb; padding: 16px; text-align: center; color: #6b7280; font-size: 12px;">
                Generated by Initiative Tracker
            </div>
        </div>
    </body>
    </html>
    """
    return html


def _generate_slack_report(summary_title, weighted_pct, issue_pct, done_issues, total_issues,
                           in_progress_issues, unassigned_count, priority_data, participants,
                           unassigned_issues, jira_link, initiative_key):
    progress_emoji = "🟢" if weighted_pct >= 75 else "🟡" if weighted_pct >= 50 else "🔴"
    
    priority_lines = []
    for p in priority_data:
        emoji = "🟢" if p['pct'] >= 75 else "🟡" if p['pct'] >= 50 else "🔴"
        bar_filled = int(p['pct'] / 10)
        bar_empty = 10 - bar_filled
        bar = "█" * bar_filled + "░" * bar_empty
        priority_lines.append(f"{emoji} *{p['name']}*: `{bar}` {p['done']}/{p['total']} ({p['pct']:.0f}%)")
    
    participant_lines = []
    for _, row in participants.head(10).iterrows():
        pct = (row["Completed"] / row["Issues"] * 100)
        emoji = "🟢" if pct >= 75 else "🟡" if pct >= 50 else "🔵"
        bar_filled = int(pct / 10)
        bar_empty = 10 - bar_filled
        bar = "█" * bar_filled + "░" * bar_empty
        participant_lines.append(f"{emoji} {row['Name']}: `{bar}` {int(row['Completed'])}/{int(row['Issues'])} ({pct:.0f}%)")
    
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "📊 Initiative Tracker Report", "emoji": True}
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"Generated: {datetime.now().strftime('%B %d, %Y at %H:%M')}"}]
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*<{jira_link}|{summary_title}>*"}
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"{progress_emoji} *Weighted Progress*\n`{weighted_pct:.0f}%`"},
                {"type": "mrkdwn", "text": f"📋 *Issues Complete*\n`{done_issues}/{total_issues}` ({issue_pct:.0f}%)"},
                {"type": "mrkdwn", "text": f"🔄 *In Progress*\n`{in_progress_issues}`"},
                {"type": "mrkdwn", "text": f"{'⚠️' if unassigned_count > 0 else '✅'} *Unassigned*\n`{unassigned_count}`"}
            ]
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*📊 By Priority*\n" + "\n".join(priority_lines)}
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*👥 Participants*\n" + "\n".join(participant_lines)}
        }
    ]
    
    if unassigned_issues:
        unassigned_text = "\n".join([
            f"• <{JIRA_BASE_URL}/browse/{i['Key']}|{i['Key']}>: {i['Summary'][:40]}..."
            for i in unassigned_issues[:5]
        ])
        blocks.append({"type": "divider"})
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*⚠️ Unassigned Issues ({unassigned_count})*\n{unassigned_text}"}
        })
    
    blocks.append({"type": "divider"})
    blocks.append({
        "type": "actions",
        "elements": [{
            "type": "button",
            "text": {"type": "plain_text", "text": "🔗 View in JIRA", "emoji": True},
            "url": jira_link,
            "style": "primary"
        }]
    })
    
    return blocks


def send_email(smtp_config, to_emails, subject, body, html_body=None):
    try:
        msg = MIMEMultipart("alternative")
        msg["From"] = smtp_config["from_email"]
        msg["To"] = ", ".join(to_emails) if isinstance(to_emails, list) else to_emails
        msg["Subject"] = subject
        
        msg.attach(MIMEText(body, "plain"))
        if html_body:
            msg.attach(MIMEText(html_body, "html"))
        
        server = smtplib.SMTP(smtp_config["server"], smtp_config["port"])
        server.starttls()
        server.login(smtp_config["username"], smtp_config["password"])
        server.sendmail(smtp_config["from_email"], to_emails, msg.as_string())
        server.quit()
        return True, "Email sent successfully!"
    except Exception as e:
        return False, f"Email failed: {str(e)}"


def send_slack_message(slack_config, channel, message, blocks=None):
    try:
        payload = {
            "channel": channel,
            "text": message,
            "mrkdwn": True
        }
        if blocks:
            payload["blocks"] = blocks
        
        response = requests.post(
            "https://slack.com/api/chat.postMessage",
            headers={
                "Authorization": f"Bearer {slack_config['bot_token']}",
                "Content-Type": "application/json"
            },
            json=payload
        )
        data = response.json()
        if data.get("ok"):
            return True, "Slack message sent successfully!"
        return False, f"Slack error: {data.get('error', 'Unknown error')}"
    except Exception as e:
        return False, f"Slack failed: {str(e)}"


def render_share_section(parent_issue, issues_data, initiative_key):
    st.markdown("---")
    st.subheader("📤 Share Report")
    
    saved_creds = load_saved_credentials()
    smtp_config = saved_creds.get("smtp", {})
    slack_config = saved_creds.get("slack", {})
    
    share_method = st.radio("Share via:", ["Email", "Slack"], horizontal=True, key="share_method")
    
    if share_method == "Email":
        with st.expander("📧 SMTP Configuration", expanded=not smtp_config):
            col1, col2 = st.columns(2)
            with col1:
                smtp_server = st.text_input("SMTP Server", value=smtp_config.get("server", "smtp.gmail.com"), key="smtp_server")
                smtp_port = st.number_input("Port", value=smtp_config.get("port", 587), key="smtp_port")
            with col2:
                smtp_user = st.text_input("Username", value=smtp_config.get("username", ""), key="smtp_user")
                smtp_pass = st.text_input("Password", type="password", value=smtp_config.get("password", ""), key="smtp_pass")
            
            from_email = st.text_input("From Email", value=smtp_config.get("from_email", smtp_config.get("username", "")), key="from_email")
            
            if st.button("💾 Save SMTP Config", key="save_smtp"):
                new_smtp = {
                    "server": smtp_server,
                    "port": int(smtp_port),
                    "username": smtp_user,
                    "password": smtp_pass,
                    "from_email": from_email
                }
                save_credentials(saved_creds.get("email", ""), saved_creds.get("token", ""), smtp_config=new_smtp)
                st.success("SMTP configuration saved!")
                st.rerun()
        
        to_emails = st.text_input(
            "Recipients",
            placeholder="email1@example.com, email2@example.com",
            help="Comma-separated email addresses",
            key="email_recipients"
        )
        
        if st.button("📧 Send Email Report", type="primary", key="send_email_btn"):
            if not to_emails:
                st.error("Please enter recipient email(s)")
            elif not smtp_config.get("username"):
                st.error("Please configure SMTP settings first")
            else:
                text_report = generate_report_summary(parent_issue, issues_data, initiative_key, format_type="text")
                html_report = generate_report_summary(parent_issue, issues_data, initiative_key, format_type="html")
                recipients = [e.strip() for e in to_emails.split(",")]
                subject = f"📊 Initiative Report: {initiative_key}"
                
                success, message = send_email(smtp_config, recipients, subject, text_report, html_body=html_report)
                if success:
                    st.success(message)
                else:
                    st.error(message)
    
    else:
        with st.expander("🔧 Slack Configuration", expanded=not slack_config):
            slack_token = st.text_input(
                "Bot Token",
                value=slack_config.get("bot_token", ""),
                type="password",
                help="Get from: Slack App > OAuth & Permissions > Bot User OAuth Token",
                key="slack_token"
            )
            
            if st.button("💾 Save Slack Config", key="save_slack"):
                save_credentials(saved_creds.get("email", ""), saved_creds.get("token", ""), slack_config={"bot_token": slack_token})
                st.success("Slack configuration saved!")
                st.rerun()
        
        slack_channel = st.text_input(
            "Channel",
            placeholder="#project-updates or @username",
            help="Channel name or user handle",
            key="slack_channel"
        )
        
        if st.button("💬 Send to Slack", type="primary", key="send_slack_btn"):
            if not slack_channel:
                st.error("Please enter a Slack channel or user")
            elif not slack_config.get("bot_token"):
                st.error("Please configure Slack settings first")
            else:
                text_report = generate_report_summary(parent_issue, issues_data, initiative_key, format_type="text")
                slack_blocks = generate_report_summary(parent_issue, issues_data, initiative_key, format_type="slack")
                success, message = send_slack_message(slack_config, slack_channel, text_report, blocks=slack_blocks)
                if success:
                    st.success(message)
                else:
                    st.error(message)
    
    with st.expander("👁️ Preview Report", expanded=False):
        preview_tab1, preview_tab2, preview_tab3 = st.tabs(["📝 Text", "🎨 HTML Preview", "📋 Copy to Docs"])
        
        @st.cache_data(ttl=300)
        def get_cached_report(_parent_fields, _issues_tuple, key, fmt):
            issues_list = [dict(i) for i in _issues_tuple]
            return generate_report_summary({"fields": _parent_fields}, issues_list, key, format_type=fmt)
        
        parent_fields = parent_issue["fields"]
        issues_tuple = tuple(tuple(sorted(d.items())) for d in issues_data) if issues_data else ()
        
        with preview_tab1:
            report = get_cached_report(parent_fields, issues_tuple, initiative_key, "text")
            st.code(report, language=None)
        
        html_report = get_cached_report(parent_fields, issues_tuple, initiative_key, "html")
        with preview_tab2:
            st.components.v1.html(html_report, height=800, scrolling=True)
        with preview_tab3:
            st.markdown("### Copy formatted report to Google Docs / Gmail")
            st.markdown("Click the button below, then **Cmd+A** (select all) → **Cmd+C** (copy) → Paste into Google Docs/Gmail")
            
            escaped_html = html_report.replace("\\", "\\\\").replace("`", "\\`").replace("$", "\\$")
            js_code = f"""
            <button onclick="openReport()" style="background-color:#1e40af;color:white;padding:12px 24px;border:none;border-radius:6px;cursor:pointer;font-size:14px;font-weight:500;">
                🔗 Open Report in New Tab
            </button>
            <script>
            function openReport() {{
                var win = window.open('', '_blank');
                win.document.write(`{escaped_html}`);
                win.document.close();
            }}
            </script>
            """
            st.components.v1.html(js_code, height=60)
            
            st.markdown("---")
            st.markdown("**Alternative:** Download and open in browser")
            st.download_button(
                "⬇️ Download HTML File",
                data=html_report,
                file_name=f"initiative_report_{initiative_key}.html",
                mime="text/html",
                key="download_html_btn"
            )


def render_results(parent_issue, issues_data, initiative_key):
    st.subheader(f"📋 {initiative_key}: {parent_issue['fields']['summary']}")
    
    if not issues_data:
        st.warning(f"No child issues found for {initiative_key}.")
        return
    
    df = pd.DataFrame(issues_data)
    
    st.markdown("---")
    st.subheader("📈 Completion Summary")
    
    total_points = df["Story Points"].sum()
    done_points = df[df["Status Category"] == "Done"]["Story Points"].sum()
    in_progress_points = df[df["Status Category"] == "In Progress"]["Story Points"].sum()
    weighted_pct = (done_points / total_points * 100) if total_points > 0 else 0
    
    total_issues = len(df)
    done_issues = len(df[df["Status Category"] == "Done"])
    in_progress_issues = len(df[df["Status Category"] == "In Progress"])
    issue_pct = (done_issues / total_issues * 100) if total_issues > 0 else 0
    
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric("Progress (weighted)", f"{weighted_pct:.0f}%", 
                 help="Weighted by story points to match JIRA's calculation")
    with col2:
        st.metric("Progress (by count)", f"{issue_pct:.0f}%", f"{done_issues}/{total_issues}")
    with col3:
        st.metric("In Progress", in_progress_issues)
    with col4:
        unassigned_count = len(df[(df["Assignee"] == "Unassigned") & (df["Status Category"] != "Done")])
        st.metric("Unassigned", unassigned_count, delta_color="inverse" if unassigned_count > 0 else "off")
    
    st.markdown("#### By Priority")
    
    def priority_color(priority):
        colors = {
            "Critical": "🔴",
            "Highest": "🟠",
            "High": "🟡",
            "Medium": "🔵",
            "Low": "🟢",
            "Lowest": "⚪",
            "None": "⚫"
        }
        return colors.get(priority, "⚫")
    
    completion_data = []
    for priority in df["Priority"].unique():
        priority_df = df[df["Priority"] == priority]
        total = len(priority_df)
        done = len(priority_df[priority_df["Status Category"] == "Done"])
        in_progress = len(priority_df[priority_df["Status Category"] == "In Progress"])
        todo = len(priority_df[priority_df["Status Category"] == "To Do"])
        pts = priority_df["Story Points"].sum()
        done_pts = priority_df[priority_df["Status Category"] == "Done"]["Story Points"].sum()
        pct_complete = (done_pts / pts * 100) if pts > 0 else 0
        
        completion_data.append({
            "Priority": f"{priority_color(priority)} {priority}",
            "Total": total,
            "Done": done,
            "In Progress": in_progress,
            "To Do": todo,
            "Points": pts,
            "% Complete": f"{pct_complete:.0f}%"
        })
    
    completion_df = pd.DataFrame(completion_data)
    priority_order = ["Critical", "Highest", "High", "Medium", "Low", "Lowest", "None"]
    completion_df["sort_key"] = completion_df["Priority"].apply(
        lambda x: priority_order.index(x) if x in priority_order else 999
    )
    completion_df = completion_df.sort_values("sort_key").drop("sort_key", axis=1)
    st.dataframe(completion_df, use_container_width=True, hide_index=True)
    
    st.markdown("---")
    st.subheader("👥 Initiative Participants")
    
    participants = df[df["Assignee"] != "Unassigned"].groupby("Assignee").agg({
        "Key": "count",
        "Story Points": "sum",
        "Status Category": lambda x: (x == "Done").sum()
    }).reset_index()
    participants.columns = ["Name", "Issues", "Points", "Completed"]
    participants["% Done"] = (participants["Completed"] / participants["Issues"] * 100).round(0).astype(int).astype(str) + "%"
    participants = participants.sort_values("Issues", ascending=False)
    
    selected_participant = st.selectbox(
        "Select team member to view their assignments:",
        ["-- Show all participants --"] + list(participants["Name"].unique()),
        key="participant_select"
    )
    
    if selected_participant == "-- Show all participants --":
        st.dataframe(participants[["Name", "Issues", "Points", "Completed", "% Done"]], 
                   use_container_width=True, hide_index=True)
    else:
        participant_issues = df[df["Assignee"] == selected_participant].copy()
        
        done_count = len(participant_issues[participant_issues["Status Category"] == "Done"])
        total_count = len(participant_issues)
        
        st.markdown(f"**{selected_participant}** — {done_count}/{total_count} completed")
        
        for status_cat in ["In Progress", "To Do", "Done"]:
            cat_issues = participant_issues[participant_issues["Status Category"] == status_cat]
            if len(cat_issues) > 0:
                with st.expander(f"{status_cat} ({len(cat_issues)})", expanded=(status_cat != "Done")):
                    for _, row in cat_issues.iterrows():
                        st.markdown(f"[{row['Key']}]({row['Link']}) - {row['Summary']} `{row['Priority']}`")
    
    st.markdown("---")
    st.subheader("⚠️ Unassigned Issues")
    
    unassigned = df[(df["Assignee"] == "Unassigned") & (df["Status Category"] != "Done")]
    
    if len(unassigned) == 0:
        st.success("All active issues are assigned!")
    else:
        st.warning(f"**{len(unassigned)} unassigned issues** need attention")
        for _, row in unassigned.iterrows():
            st.markdown(f"[{row['Key']}]({row['Link']}) - {row['Summary']} | `{row['Priority']}` | {row['Status']}")
    
    with st.expander("📋 All Issues", expanded=False):
        sort_col1, sort_col2 = st.columns([1, 3])
        with sort_col1:
            sort_by = st.selectbox("Sort by", ["Status", "Priority", "Assignee", "Story Points"], key="sort_issues")
        
        status_order = {"To Do": 0, "In Progress": 1, "Done": 2}
        priority_order = {"Critical": 0, "Highest": 1, "High": 2, "Medium": 3, "Low": 4, "Lowest": 5, "None": 6}
        
        display_df = df[["Link", "Summary", "Status", "Status Category", "Priority", "Assignee", "Story Points"]].copy()
        
        if sort_by == "Status":
            display_df["_sort"] = display_df["Status Category"].map(status_order)
            display_df = display_df.sort_values("_sort").drop("_sort", axis=1)
        elif sort_by == "Priority":
            display_df["_sort"] = display_df["Priority"].map(priority_order)
            display_df = display_df.sort_values("_sort").drop("_sort", axis=1)
        else:
            display_df = display_df.sort_values(sort_by)
        
        def color_status(cat):
            if cat == "Done":
                return "🟢"
            elif cat == "In Progress":
                return "🟡"
            return "⚪"
        
        def priority_text_color(val):
            colors = {
                "Critical": "color: #FF0000; font-weight: bold",
                "Highest": "color: #FF6600; font-weight: bold",
                "High": "color: #FFAA00",
                "Medium": "color: #0066FF",
                "Low": "color: #00AA00",
                "Lowest": "color: #888888",
                "None": "color: #444444"
            }
            return colors.get(val, "")
        
        display_df["Status"] = display_df.apply(lambda r: f"{color_status(r['Status Category'])} {r['Status']}", axis=1)
        display_df = display_df.drop("Status Category", axis=1)
        display_df = display_df.rename(columns={"Link": "Key"})
        
        styled_df = display_df.style.applymap(priority_text_color, subset=["Priority"])
        
        st.dataframe(
            styled_df,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Key": st.column_config.LinkColumn(
                    "Key",
                    display_text=f"{JIRA_BASE_URL}/browse/(.+)$"
                )
            }
        )
    
    render_share_section(parent_issue, issues_data, initiative_key)

def main():
    st.title("📊 Initiative Tracker")
    
    params = st.query_params
    url_key = params.get("key", "")
    
    if "init_key" not in st.session_state:
        st.session_state.init_key = url_key if url_key else ""
    
    with st.sidebar:
        st.header("🔐 JIRA Authentication")
        
        saved_creds = load_saved_credentials()
        default_email = saved_creds.get("email", "")
        default_token = saved_creds.get("token", "")
        
        jira_email = st.text_input("JIRA Email", value=default_email, key="jira_email_input")
        jira_token = st.text_input("API Token", value=default_token, type="password", key="jira_token_input")
        
        col1, col2 = st.columns(2)
        with col1:
            if st.button("💾 Save", use_container_width=True):
                if jira_email and jira_token:
                    save_credentials(jira_email, jira_token)
                    st.success("Saved!")
        with col2:
            if st.button("🗑️ Clear", use_container_width=True):
                clear_credentials()
                st.rerun()
        
        if jira_email and jira_token:
            st.session_state["jira_email"] = jira_email
            st.session_state["jira_token"] = jira_token
            st.success("✅ Credentials set")
        
        st.markdown("---")
        st.markdown("[Get API Token](https://id.atlassian.com/manage-profile/security/api-tokens)")
    
    def on_change():
        st.session_state.init_key = st.session_state.init_input
    
    initiative_key = st.text_input(
        "Enter Initiative JIRA Key",
        value=st.session_state.get("init_key", ""),
        placeholder="e.g., FDBCORE-19391",
        help="Enter the parent initiative/epic/milestone JIRA key to track",
        key="init_input",
        on_change=on_change
    )
    key_to_use = st.session_state.get("init_key", "") or initiative_key
    
    track_button = st.button("🔍 Track", type="primary")
    
    if track_button:
        auth = get_jira_auth()
        if not auth:
            st.error("Please enter your JIRA credentials in the sidebar.")
        elif not key_to_use:
            st.error("Please enter an Initiative Key.")
        else:
            with st.spinner(f"Fetching data for {key_to_use}..."):
                parent_issue, issues_data, error = load_initiative_data(key_to_use, auth)
                
                if error:
                    st.error(error)
                else:
                    st.session_state["cached_parent"] = parent_issue
                    st.session_state["cached_issues"] = issues_data
                    st.session_state["cached_key"] = key_to_use
    
    if "cached_issues" in st.session_state and st.session_state.get("cached_key"):
        render_results(
            st.session_state["cached_parent"],
            st.session_state["cached_issues"],
            st.session_state["cached_key"]
        )

if __name__ == "__main__":
    main()
