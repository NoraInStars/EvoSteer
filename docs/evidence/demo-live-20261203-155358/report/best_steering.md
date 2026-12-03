---
inclusion: always
---
# Project rules
- Before finishing, run the complete existing test suite, not only the tests you added, and make sure nothing regressed.
- Run tests with pytest and read the failure output carefully before changing code in response.
- Add type hints to new Python functions and keep them consistent with the type hints already in the file.
- Re-read the task statement at the end and check each stated requirement against the final behaviour before stopping.
- For command line programs, run them with sample arguments, including invalid ones, and check the exit code and the output.
- Use search tools to find all usages of a name before renaming or changing it, and update every usage.
- Use descriptive names for variables and functions. Avoid single-letter names outside short loops.
