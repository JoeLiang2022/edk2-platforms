#!/usr/bin/env python3
"""
Comprehensive verification script for edk2-platforms repository.
Checks documentation completeness, code quality, and CI configuration validity.
"""

import sys
import os
import re
import pathlib
import tomllib

def check_docs_architecture():
    """Check docs/ARCHITECTURE.md exists, is large enough, and contains required content."""
    check_id = "docs-architecture"
    path = pathlib.Path("docs/ARCHITECTURE.md")
    
    if not path.exists():
        print(f"[FAIL] {check_id} File docs/ARCHITECTURE.md does not exist")
        return False
    
    content = path.read_text(encoding="utf-8", errors="replace")
    
    # Check file size > 1000 bytes
    if len(content) <= 1000:
        print(f"[FAIL] {check_id} File size {len(content)} bytes is not > 1000")
        return False
    
    # Check for at least one line starting with "## " (section heading)
    if not re.search(r'^## ', content, re.MULTILINE):
        print(f"[FAIL] {check_id} No section heading found (## )")
        return False
    
    # Check for required keywords (case-sensitive)
    if "V3000" not in content:
        print(f"[FAIL] {check_id} Keyword 'V3000' not found")
        return False
    
    if "Tomahawk" not in content:
        print(f"[FAIL] {check_id} Keyword 'Tomahawk' not found")
        return False
    
    print(f"[PASS] {check_id} docs/ARCHITECTURE.md is valid")
    return True


def check_docs_suitability():
    """Check docs/SWITCH_SUITABILITY.md exists, is large enough, and contains required content."""
    check_id = "docs-suitability"
    path = pathlib.Path("docs/SWITCH_SUITABILITY.md")
    
    if not path.exists():
        print(f"[FAIL] {check_id} File docs/SWITCH_SUITABILITY.md does not exist")
        return False
    
    content = path.read_text(encoding="utf-8", errors="replace")
    
    # Check file size > 1000 bytes
    if len(content) <= 1000:
        print(f"[FAIL] {check_id} File size {len(content)} bytes is not > 1000")
        return False
    
    # Check for at least one line starting with "## " (section heading)
    if not re.search(r'^## ', content, re.MULTILINE):
        print(f"[FAIL] {check_id} No section heading found (## )")
        return False
    
    # Check for "適用性" keyword
    if "適用性" not in content:
        print(f"[FAIL] {check_id} Keyword '適用性' not found")
        return False
    
    print(f"[PASS] {check_id} docs/SWITCH_SUITABILITY.md is valid")
    return True


def check_cirrus_no_todo():
    """Recursively scan CirrusLogic5430Dxe for TODO tokens (case-insensitive)."""
    check_id = "cirrus-no-todo"
    base_dir = pathlib.Path("Drivers/OptionRomPkg/CirrusLogic5430Dxe")
    
    if not base_dir.exists():
        print(f"[FAIL] {check_id} Directory {base_dir} does not exist")
        return False
    
    # Pattern for TODO token (word boundary, case-insensitive)
    todo_pattern = re.compile(r'\bTODO\b', re.IGNORECASE)
    violations = []
    
    # Scan all .c, .h, .inf files recursively
    for ext in ['*.c', '*.h', '*.inf']:
        for file_path in base_dir.glob(f'**/{ext}'):
            try:
                content = file_path.read_text(encoding="utf-8", errors="replace")
                for line_no, line in enumerate(content.splitlines(), start=1):
                    if todo_pattern.search(line):
                        violations.append((file_path, line_no, line.strip()))
            except Exception as e:
                print(f"[FAIL] {check_id} Error reading {file_path}: {e}")
                return False
    
    if violations:
        msg = f"Found {len(violations)} TODO token(s):"
        for file_path, line_no, line in violations:
            msg += f"\n    {file_path}:{line_no}: {line}"
        print(f"[FAIL] {check_id} {msg}")
        return False
    
    print(f"[PASS] {check_id} No TODO tokens found in CirrusLogic5430Dxe")
    return True


def check_toml_valid():
    """Validate .supervisor/ci.toml format and structure."""
    check_id = "toml-valid"
    path = pathlib.Path(".supervisor/ci.toml")
    
    if not path.exists():
        print(f"[FAIL] {check_id} File .supervisor/ci.toml does not exist")
        return False
    
    try:
        with open(path, 'rb') as f:
            config = tomllib.load(f)
    except Exception as e:
        print(f"[FAIL] {check_id} Failed to parse TOML: {e}")
        return False
    
    # Check top-level keys: only 'tools' and 'steps' allowed
    allowed_top_keys = {'tools', 'steps'}
    if not set(config.keys()).issubset(allowed_top_keys):
        invalid_keys = set(config.keys()) - allowed_top_keys
        print(f"[FAIL] {check_id} Invalid top-level keys: {invalid_keys}")
        return False
    
    # Check 'steps' exists, is a list, and has at least 1 element
    if 'steps' not in config:
        print(f"[FAIL] {check_id} Missing 'steps' key")
        return False
    
    if not isinstance(config['steps'], list):
        print(f"[FAIL] {check_id} 'steps' is not a list")
        return False
    
    if len(config['steps']) < 1:
        print(f"[FAIL] {check_id} 'steps' list has less than 1 element")
        return False
    
    # Validate each step
    allowed_step_keys = {'name', 'run', 'dir', 'env'}
    for idx, step in enumerate(config['steps']):
        if not isinstance(step, dict):
            print(f"[FAIL] {check_id} Step {idx} is not a dict")
            return False
        
        # Check allowed keys
        if not set(step.keys()).issubset(allowed_step_keys):
            invalid_keys = set(step.keys()) - allowed_step_keys
            print(f"[FAIL] {check_id} Step {idx} has invalid keys: {invalid_keys}")
            return False
        
        # Check required keys and types
        if 'name' not in step or not isinstance(step['name'], str):
            print(f"[FAIL] {check_id} Step {idx} missing or invalid 'name' (must be string)")
            return False
        
        if 'run' not in step or not isinstance(step['run'], str):
            print(f"[FAIL] {check_id} Step {idx} missing or invalid 'run' (must be string)")
            return False
    
    print(f"[PASS] {check_id} .supervisor/ci.toml is valid")
    return True


def main():
    """Run all checks and report results."""
    checks = [
        check_docs_architecture,
        check_docs_suitability,
        check_cirrus_no_todo,
        check_toml_valid,
    ]
    
    results = []
    for check in checks:
        try:
            result = check()
            results.append(result)
        except Exception as e:
            print(f"[ERROR] Exception in {check.__name__}: {e}")
            results.append(False)
    
    # Summary
    passed = sum(results)
    failed = len(results) - passed
    print(f"Summary: {passed} passed, {failed} failed")
    
    # Exit code
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
