@echo off
set CMK_VERSION="3.0.0-beta.1"
echo ^<^<^<win_netstat^>^>^>
netstat -anp TCP & netstat -anp TCPv6 & netstat -anp UDP
