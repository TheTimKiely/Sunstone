@echo off
rem Runs a sunstone command for the install in this folder, such as
rem   .\sunstone-<install>.bat db init
rem Rename it to sunstone-<install>.bat, and set SUNSTONE_CODE below to the Sunstone
rem repository. It is deliberately not called sunstone.bat: typing plain `sunstone` here
rem must not run a command on another install.
setlocal
set "SUNSTONE_CODE=<REPO_DIR>"
set "SUNSTONE_INSTALL_DIR=%~dp0"
"%SUNSTONE_CODE%\.venv\Scripts\sunstone.exe" %*
