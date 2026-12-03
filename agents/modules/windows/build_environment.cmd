::  Python installer script
::  May be called only from exec_cmd.bat

@echo off
if not defined save_dir powershell Write-Host "This script must be called using exec_cmd" -foreground red && exit /b 2
if not exist %save_dir% powershell Write-Host "`'%save_dir%`' absent" -foreground red && exit /b 4
cd %save_dir%
set PIPENV_VENV_IN_PROJECT=true
set PIPENV_ALWAYS_COPY=true
set PIPENV_NO_INHERIT=true
set PIPENV_DEFAULT_PYTHON_VERSION="%cd%"
set PYTHONPATH=%cd%\Lib\;%cd%\DLLs\
set PYTHONHOME=%cd%
set PATH=%cd%\;%cd%\Scripts\;%PATH%
:: cryptography links the OpenSSL DLLs of our CPython instead of bundling its own
set PIP_NO_BINARY=cryptography
:: the OpenSSL that CPython's PCbuild\python.props builds against
set py_src=%cur_dir%\python\%PY_VER%\%p_full_name%
for /f %%v in ('powershell -NoProfile -Command "([regex]'openssl-bin-[0-9.]+').Match((Get-Content -Raw '%py_src%\PCbuild\python.props')).Value"') do set OPENSSL_LIB_DIR=%py_src%\externals\%%v\win32
if not exist %OPENSSL_LIB_DIR%\libcrypto.lib powershell Write-Host "No OpenSSL of CPython found" -Foreground Red && exit /b 7
set OPENSSL_INCLUDE_DIR=%OPENSSL_LIB_DIR%\include
set OPENSSL_STATIC=0
:: CPython ships no legacy.dll: without this, every import warns on stderr
set CRYPTOGRAPHY_BUILD_OPENSSL_NO_LEGACY=1
set CARGO_BUILD_TARGET=i686-pc-windows-msvc
:: the Rust channel of cmk-agent-ctl
for /f "tokens=2 delims== " %%c in ('findstr /b channel %cur_dir%\..\..\..\packages\host\rust-toolchain.toml') do set RUSTUP_TOOLCHAIN=%%~c
rustup toolchain install %RUSTUP_TOOLCHAIN% --profile minimal --target %CARGO_BUILD_TARGET% || exit /b 6
%cd%\python.exe -m pipenv sync --python=%cd%\python.exe || exit /b 5
:: we use plain copy since 3.12(changed location of files)
xcopy %build_dir%\win32\binaries\*.* %save_dir%\.venv\Scripts /Y /Q || powershell Write-Host "`'%save_dir%`' xcopy failed" -Foreground red && exit /b 8

exit /b 0
