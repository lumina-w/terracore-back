#!/usr/bin/env python3
"""
GitHub Docs Sync Script

Synchronizes technical documentation and product updates from GitHub repos
to Google Drive every 12 hours.

Reads:
  - terracore-back and terracore-front: merged commits, closed PRs, ADR files
  - terracore-page: content/copy changes related to pricing, plans, features

Writes to Google Drive folders:
  - architecture/: ADR and architecture docs
  - product/: product, pricing, and features documentation
"""

import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from google.oauth2 import service_account
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from github import Github, GithubException

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Configuration
DRIVE_FOLDER_ARCHITECTURE = "1Vwxr6krDRy0iIaHSu-CAL_NuNMUl5t4_"  # architecture/
DRIVE_FOLDER_PRODUCT = "1RPpYlcTxlhA-9puITAGgrXRgbrAXlN2L"  # product/

REPOS = {
    "backend": {
        "name": "lumina-w/terracore-back",
        "type": "backend",
        "adr_paths": ["docs/adr", "adr"],
    },
    "frontend": {
        "name": "lumina-w/terracore-front",
        "type": "frontend",
        "adr_paths": ["docs/adr", "adr"],
    },
    "landing": {
        "name": "lumina-w/terracore-page",
        "type": "landing",
        "content_paths": ["src/content", "content", "docs"],
        "content_patterns": ["pricing", "plans", "features", "product"],
    },
}

SCOPES = ['https://www.googleapis.com/auth/drive']

results = {"architecture": [], "product": [], "errors": []}


def init_google_drive():
    """Initialize Google Drive API client using service account."""
    try:
        key_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_KEY")
        if not key_json:
            raise ValueError("GOOGLE_SERVICE_ACCOUNT_KEY environment variable not set")

        credentials_dict = json.loads(key_json)
        credentials = service_account.Credentials.from_service_account_info(
            credentials_dict, scopes=SCOPES
        )
        return build("drive", "v3", credentials=credentials)
    except Exception as e:
        logger.error(f"Failed to initialize Google Drive: {e}")
        raise


def init_github():
    """Initialize GitHub API client."""
    token = os.environ.get("GH_READ_TOKEN")
    if not token:
        raise ValueError("GH_READ_TOKEN environment variable not set")
    return Github(token)


def get_or_create_doc(drive_service, folder_id: str, doc_name: str) -> str:
    """
    Get existing Google Doc by name, or create new one if not found.
    Returns document ID.
    """
    try:
        # Search for existing document
        query = f"name='{doc_name}' and '{folder_id}' in parents and trashed=false"
        results = drive_service.files().list(
            q=query,
            spaces="drive",
            fields="files(id, name)",
            pageSize=1
        ).execute()

        files = results.get("files", [])
        if files:
            logger.info(f"Found existing document: {doc_name}")
            return files[0]["id"]

        # Create new document
        logger.info(f"Creating new document: {doc_name}")
        file_metadata = {
            "name": doc_name,
            "mimeType": "application/vnd.google-apps.document",
            "parents": [folder_id],
        }
        file = drive_service.files().create(body=file_metadata, fields="id").execute()
        return file.get("id")
    except Exception as e:
        logger.error(f"Error managing document {doc_name}: {e}")
        raise


def get_merged_commits_since(gh: Github, repo_name: str, hours: int = 12) -> List[Dict]:
    """Get commits merged to main in the last N hours."""
    try:
        repo = gh.get_repo(repo_name)
        since = datetime.utcnow() - timedelta(hours=hours)

        commits = repo.get_commits(
            sha="main",
            since=since
        )

        result = []
        for commit in commits:
            result.append({
                "sha": commit.sha[:7],
                "message": commit.commit.message.split('\n')[0],
                "author": commit.commit.author.name,
                "date": commit.commit.author.date.isoformat(),
            })
        logger.info(f"Found {len(result)} commits in {repo_name} since {since}")
        return result
    except GithubException as e:
        error_msg = f"GitHub error fetching commits from {repo_name}: {e}"
        logger.error(error_msg)
        results["errors"].append(error_msg)
        return []
    except Exception as e:
        error_msg = f"Error fetching commits from {repo_name}: {e}"
        logger.error(error_msg)
        results["errors"].append(error_msg)
        return []


def get_closed_prs_since(gh: Github, repo_name: str, hours: int = 12) -> List[Dict]:
    """Get closed pull requests in the last N hours."""
    try:
        repo = gh.get_repo(repo_name)
        since = datetime.utcnow() - timedelta(hours=hours)

        prs = repo.get_pulls(
            state="closed",
            sort="updated",
            direction="desc"
        )

        result = []
        for pr in prs:
            if pr.updated_at >= since:
                result.append({
                    "number": pr.number,
                    "title": pr.title,
                    "author": pr.user.login,
                    "closed_at": pr.closed_at.isoformat(),
                    "merged": pr.merged,
                })
            else:
                break

        logger.info(f"Found {len(result)} closed PRs in {repo_name} since {since}")
        return result
    except GithubException as e:
        error_msg = f"GitHub error fetching PRs from {repo_name}: {e}"
        logger.error(error_msg)
        results["errors"].append(error_msg)
        return []
    except Exception as e:
        error_msg = f"Error fetching PRs from {repo_name}: {e}"
        logger.error(error_msg)
        results["errors"].append(error_msg)
        return []


def find_files_in_paths(repo_path: str, path_patterns: List[str], file_pattern: str) -> List[str]:
    """Find files matching pattern in given paths."""
    found = []
    repo_path = Path(repo_path)

    for pattern in path_patterns:
        search_path = repo_path / pattern
        if search_path.exists() and search_path.is_dir():
            for file in search_path.rglob(file_pattern):
                found.append(str(file.relative_to(repo_path)))

    return found


def extract_adr_files(repo_path: str, repo_name: str) -> List[Dict]:
    """Extract ADR (Architecture Decision Record) files."""
    adr_files = find_files_in_paths(repo_path, ["docs/adr", "adr"], "*.md")

    result = []
    for adr_file in adr_files:
        full_path = Path(repo_path) / adr_file
        try:
            with open(full_path, "r", encoding="utf-8") as f:
                content = f.read()
                # Extract title from first line or filename
                title = adr_file.split("/")[-1].replace(".md", "")
                result.append({
                    "repo": repo_name,
                    "file": adr_file,
                    "title": title,
                    "preview": content[:200],
                })
        except Exception as e:
            logger.warning(f"Could not read ADR file {adr_file}: {e}")

    logger.info(f"Found {len(result)} ADR files in {repo_name}")
    return result


def extract_content_files(repo_path: str, repo_name: str, patterns: List[str]) -> List[Dict]:
    """Extract content files matching patterns."""
    content_files = find_files_in_paths(
        repo_path,
        ["src/content", "content", "docs"],
        "*.md"
    )

    result = []
    for content_file in content_files:
        # Check if file matches any pattern
        if any(pattern.lower() in content_file.lower() for pattern in patterns):
            full_path = Path(repo_path) / content_file
            try:
                with open(full_path, "r", encoding="utf-8") as f:
                    content = f.read()
                    result.append({
                        "repo": repo_name,
                        "file": content_file,
                        "title": content_file.split("/")[-1].replace(".md", ""),
                        "preview": content[:200],
                    })
            except Exception as e:
                logger.warning(f"Could not read content file {content_file}: {e}")

    logger.info(f"Found {len(result)} content files in {repo_name}")
    return result


def format_architecture_doc_content(backend_data: Dict, frontend_data: Dict, adr_files: List[Dict]) -> str:
    """Format architecture documentation content."""
    timestamp = datetime.utcnow().isoformat()

    content = f"""# Architecture Sync Report
Generated: {timestamp}

## Backend (terracore-back)

### Recent Commits
"""
    if backend_data.get("commits"):
        for commit in backend_data["commits"][:10]:
            content += f"\n- {commit['sha']}: {commit['message'][:60]} ({commit['author']})"
    else:
        content += "\nNo recent commits."

    content += "\n\n### Closed PRs\n"
    if backend_data.get("prs"):
        for pr in backend_data["prs"][:10]:
            status = "✓ Merged" if pr["merged"] else "✗ Not merged"
            content += f"\n- #{pr['number']}: {pr['title']} [{status}] - {pr['author']}"
    else:
        content += "\nNo closed PRs."

    content += "\n\n## Frontend (terracore-front)\n\n### Recent Commits\n"
    if frontend_data.get("commits"):
        for commit in frontend_data["commits"][:10]:
            content += f"\n- {commit['sha']}: {commit['message'][:60]} ({commit['author']})"
    else:
        content += "\nNo recent commits."

    content += "\n\n### Closed PRs\n"
    if frontend_data.get("prs"):
        for pr in frontend_data["prs"][:10]:
            status = "✓ Merged" if pr["merged"] else "✗ Not merged"
            content += f"\n- #{pr['number']}: {pr['title']} [{status}] - {pr['author']}"
    else:
        content += "\nNo closed PRs."

    content += "\n\n## Architecture Decision Records (ADRs)\n"
    if adr_files:
        for adr in adr_files:
            content += f"\n- **{adr['repo']}**: {adr['file']}\n  Title: {adr['title']}"
    else:
        content += "\nNo ADR files found."

    return content


def format_product_doc_content(content_files: List[Dict]) -> str:
    """Format product documentation content."""
    timestamp = datetime.utcnow().isoformat()

    content = f"""# Product Documentation Sync
Generated: {timestamp}

## Content Files from terracore-page

"""
    if content_files:
        for file in content_files[:20]:
            content += f"\n### {file['title']}\n"
            content += f"**File**: {file['file']}\n"
            content += f"**Preview**: {file['preview'][:150]}...\n"
    else:
        content += "No product content files found."

    return content


def update_google_doc(drive_service, doc_id: str, content: str) -> bool:
    """Update Google Doc content using Docs API."""
    try:
        from googleapiclient.discovery import build as build_docs
        docs_service = build_docs("docs", "v1", credentials=drive_service.auth)

        requests = [
            {
                "deleteContentRange": {
                    "range": {
                        "startIndex": 1,
                        "endIndex": -1,
                    }
                }
            },
            {
                "insertText": {
                    "text": content,
                    "location": {"index": 1},
                }
            }
        ]

        docs_service.documents().batchUpdate(
            documentId=doc_id,
            body={"requests": requests}
        ).execute()

        logger.info(f"Updated document {doc_id}")
        return True
    except Exception as e:
        logger.error(f"Error updating Google Doc {doc_id}: {e}")
        return False


def main():
    """Main sync function."""
    logger.info("Starting docs sync...")
    start_time = datetime.utcnow()

    try:
        # Initialize clients
        drive_service = init_google_drive()
        gh = init_github()
        logger.info("Initialized Google Drive and GitHub APIs")

        # Fetch data from backend and frontend repos
        backend_data = {
            "commits": get_merged_commits_since(gh, REPOS["backend"]["name"]),
            "prs": get_closed_prs_since(gh, REPOS["backend"]["name"]),
        }

        frontend_data = {
            "commits": get_merged_commits_since(gh, REPOS["frontend"]["name"]),
            "prs": get_closed_prs_since(gh, REPOS["frontend"]["name"]),
        }

        # Extract ADR files from cloned repos
        adr_files = []
        for repo_type in ["backend", "frontend"]:
            repo_path = f"repos/{repo_type.replace('_', '-').replace('backend', 'terracore-back').replace('frontend', 'terracore-front')}"
            if Path(repo_path).exists():
                adr_files.extend(extract_adr_files(repo_path, REPOS[repo_type]["name"]))

        # Extract content files from landing page repo
        content_files = []
        landing_path = "repos/terracore-page"
        if Path(landing_path).exists():
            content_files = extract_content_files(
                landing_path,
                REPOS["landing"]["name"],
                REPOS["landing"]["content_patterns"]
            )

        # Format and update architecture document
        arch_content = format_architecture_doc_content(backend_data, frontend_data, adr_files)
        arch_doc_name = f"Architecture Sync - {datetime.utcnow().strftime('%Y-%m-%d')}"
        arch_doc_id = get_or_create_doc(drive_service, DRIVE_FOLDER_ARCHITECTURE, arch_doc_name)
        if update_google_doc(drive_service, arch_doc_id, arch_content):
            results["architecture"].append(arch_doc_name)

        # Format and update product document
        product_content = format_product_doc_content(content_files)
        product_doc_name = f"Product Sync - {datetime.utcnow().strftime('%Y-%m-%d')}"
        product_doc_id = get_or_create_doc(drive_service, DRIVE_FOLDER_PRODUCT, product_doc_name)
        if update_google_doc(drive_service, product_doc_id, product_content):
            results["product"].append(product_doc_name)

        # Log results
        elapsed = (datetime.utcnow() - start_time).total_seconds()
        logger.info(f"Sync completed in {elapsed:.2f}s")
        logger.info(f"Results: {json.dumps(results, indent=2)}")

        # Write results file
        results_file = "/tmp/docs_sync_results.txt"
        with open(results_file, "w") as f:
            f.write(json.dumps(results, indent=2))
        logger.info(f"Results written to {results_file}")

        return 0

    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        results["errors"].append(str(e))
        results_file = "/tmp/docs_sync_results.txt"
        with open(results_file, "w") as f:
            f.write(json.dumps(results, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
