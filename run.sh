#!/usr/bin/env bash

# Simple Outreach Agent launcher. Named commands remain cron-friendly.
set -uo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR" || exit 1

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
WHITE='\033[1;37m'
NC='\033[0m'
if [[ ! -t 1 ]]; then
    RED=''
    GREEN=''
    YELLOW=''
    BLUE=''
    CYAN=''
    WHITE=''
    NC=''
fi

if [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
    PYTHON="$PROJECT_DIR/.venv/bin/python"
else
    PYTHON="$(command -v python3 || true)"
fi

if [[ -z "$PYTHON" || ! -x "$PYTHON" ]]; then
    printf "${RED}Error: Python 3.11+ was not found.${NC}\n" >&2
    printf "Create a .venv and install the project dependencies first.\n" >&2
    exit 127
fi

draw_box() {
    local label="$1"
    local width=$((${#label} + 4))
    printf "${CYAN}╔"
    for ((i = 0; i < width; i++)); do printf "═"; done
    printf "╗${NC}\n"
    printf "${CYAN}║  ${WHITE}%-${#label}s${CYAN}  ║${NC}\n" "$label"
    printf "${CYAN}╚"
    for ((i = 0; i < width; i++)); do printf "═"; done
    printf "╝${NC}\n"
}

show_help() {
    echo "Simple Outreach Agent"
    echo "====================="
    echo
    echo "Usage: ./run.sh [command]"
    echo "       ./run.sh                 Open the interactive menu"
    echo
    echo "Commands:"
    echo "  collect   Fetch and rank job listings once"
    echo "  list      Show collected job listings in the terminal"
    echo "  send      Send all eligible unsent posting emails without per-email review"
    echo "  send-all  Send generated outreach to all unsent posting email addresses"
    echo "  web       Start the local review page"
    echo "  view-db   Show the SQLite data in the terminal"
    echo "  clear-data  Delete local listings and generated search result TXT files"
    echo "  daily     Run the continuous collector and send scheduler"
    echo "  help      Show this help"
    echo
    echo "Cron example:"
    echo "  45 8 * * * $PROJECT_DIR/run.sh collect >> $PROJECT_DIR/run.log 2>&1"
    echo "  */15 * * * * $PROJECT_DIR/run.sh send >> $PROJECT_DIR/run.log 2>&1"
}

run_command() {
    case "$1" in
        web)
            if ! "$PYTHON" -c 'import fastapi, uvicorn' >/dev/null 2>&1; then
                printf "${RED}The review page needs FastAPI and Uvicorn, but they are missing from this Python environment.${NC}\n" >&2
                printf "Install the project dependencies with:\n  %s -m pip install -e %s\n" "$PYTHON" "$PROJECT_DIR" >&2
                return 1
            fi
            printf "${BLUE}Running: web${NC}\n"
            echo "----------------------------------------"
            "$PYTHON" -m outreach_agent.cli web
            local result=$?
            if [[ $result -eq 0 ]]; then
                printf "${GREEN}✓ Command completed successfully.${NC}\n"
            else
                printf "${RED}✗ Command failed (exit %s).${NC}\n" "$result"
            fi
            return "$result"
            ;;
        collect|list|send|send-all|daily|run|view-db|clear-data)
            printf "${BLUE}Running: %s${NC}\n" "$1"
            echo "----------------------------------------"
            "$PYTHON" -m outreach_agent.cli "$1"
            local result=$?
            if [[ $result -eq 0 ]]; then
                printf "${GREEN}✓ Command completed successfully.${NC}\n"
            else
                printf "${RED}✗ Command failed (exit %s).${NC}\n" "$result"
            fi
            return "$result"
            ;;
        help|--help|-h)
            show_help
            ;;
        *)
            printf "${RED}Unknown command: %s${NC}\n\n" "$1" >&2
            show_help >&2
            return 2
            ;;
    esac
}

show_menu() {
    if [[ -t 1 ]]; then clear; fi
    echo
    draw_box "Simple Outreach Agent"
    echo
    printf "${WHITE}Choose an action:${NC}\n\n"
    printf "${CYAN}1.${NC} Collect and rank jobs once\n"
    printf "${CYAN}2.${NC} Send to all unsent job posting email addresses\n"
    printf "${CYAN}3.${NC} Review and edit leads in the web page\n"
    printf "${CYAN}4.${NC} View data stored in SQLite\n"
    printf "${CYAN}5.${NC} Delete all local listings and search result TXT files\n"
    printf "${CYAN}0.${NC} Exit\n\n"
    printf "Enter your choice (1, 2, 3, 4, 5 or 0): "
}

if [[ $# -gt 0 ]]; then
    run_command "$1"
    exit $?
fi

if [[ ! -t 0 ]]; then
    show_help
    exit 2
fi

while true; do
    show_menu
    IFS= read -r choice || exit 0
    case "$choice" in
        1) command_name=collect ;;
        2) command_name=send-all ;;
        3) command_name=web ;;
        4) command_name=view-db ;;
        5) command_name=clear-data ;;
        0) printf "\n${GREEN}Exiting.${NC}\n"; exit 0 ;;
        *) printf "${RED}Invalid choice. Select 1, 2, 3, 4, 5 or 0.${NC}\n"; continue ;;
    esac

    run_command "$command_name"
    result=$?
    if [[ "$command_name" == web || "$command_name" == daily ]]; then
        # These commands stay active until interrupted, so they do not return here normally.
        continue
    fi
    printf "\n"
    read -r -p "Press Enter to return to the menu..." _ || true
done
