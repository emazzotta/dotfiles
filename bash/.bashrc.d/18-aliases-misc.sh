#!/bin/bash
### BREW ###
alias brew='arch -arm64 brew'
alias bri='brew install'
alias bru='brew uninstall'
alias bup='echo "Updating Brew and uv tools";git -C "$(brew --repo)" fetch --tags;brew update;brew upgrade --formula;brew cu -afy --cleanup;brew cleanup;rm_brew_pkg;uv tool upgrade --all'

### PYTHON / VENV ###
alias av='if [ -f "./venv/bin/activate"  ]; then source "./venv/bin/activate"; else source "$VENV_PYTHON_3/bin/activate"; fi'
alias dv='deactivate'
alias py='av;ptpython;dv'
alias reinstall_py='rm -rf "$VENV_PYTHON_3";UV_PROJECT_ENVIRONMENT="$VENV_PYTHON_3" uv sync --locked --project "$DOTFILESPATH/python" && av'
alias autopep='av;find . -name "*py" | xargs -I {} autopep8 -i {};dv'

### JAVA / SDKMAN ###
alias jv='java -version'
alias sdkmanupdate='yes | sdk update;rmjsdk'

### GRADLE ###
alias gb='./gradlew build'
alias gbrun='./gradlew bootRun'

### KUBERNETES ###
alias k='kubectl'
alias kn='kubens'

### TMUX ###
alias tm='tmux'
alias tmk='tmux kill-session -t'
alias tml='tmux ls'
alias to='tmux-overview'
alias trp='tmux source-file ~/.tmux.conf' # reload tmux conf

### FILE UTILS ###
alias ll='ls -lah'
alias ls='lsd'
alias l='printf "\033[H\033[2J"'
alias diff='icdiff'
alias grep='grep -i --color=auto'
alias see="fzf --preview 'less {}'"
alias vi='vim'

### FILE SERVER ###
alias fget='fileserver get'
alias fls='fileserver ls'
alias frm='fileserver rm'
alias fs='fileserver'
alias fup='fileserver up'

### ENCODING ###
alias asciitoutf='iconv -f US-ASCII -t utf-8'
alias isotoutf='iconv -f iso-8859-1 -t utf-8'
alias bom='echo -ne "\xEF\xBB\xBF"'

### FORMATTING ###
alias autoc='find . -iname "*.h" -o -iname "*.c" -o -iname "*.cpp" | xargs clang-format -style=file -i'

### SHORTCUTS ###
alias claude='cl'
alias e='exit'
alias mc='m clean'
alias mci='mc install'

### DATE / TIME ###
alias now='print_and_copy $(date "+%Y-%m-%d-%H-%M-%S")'
alias unow='print_and_copy $(date +%s)'
alias tz='date "+%z %Z"'
alias timer='echo "Timer started. Stop with Ctrl-D." && date && time cat && date'

### MEMORY / MONITORING ###
alias ram='mem'

### FZF / EDITORS ###
alias psh='pwsh'
alias wsh='wpsh'

### CRON ###
alias ce='crontab_editor'
alias cre='crontab_editor'
alias crl='crontab -l'
alias cronlist='crontab -l'

### YARN / NODE ###
alias wscat='npx wscat'

### DOWNLOADS / ARCHIVES ###
alias dload='aria2c'
alias mpc='pwuncompress "$GDRIVEDIR/Dokumente/Zipped_PW/MPC.7z" -o "$DESKDIR"'
alias spacey='pwuncompress "$ZIPS_DIR/Spacey.7z"'
alias pwz='source envify PASSWORD_ZIPS && echo -ne "$PASSWORD_ZIPS" | pbcopy'

### UPDATES ###
alias macsoftwareupdate='softwareupdate -i -a'
alias pvdup='(cd "$PRIVATE_PROJECTS/plexius-video-downloader" && git pull && bun run build) && _open_in_default_browser "chrome://extensions"'
if [ "$DOTFILES_OS" = "macos" ]; then
    alias update='macsoftwareupdate;bup;npm install -g npm;sdkmanupdate;vimpluginupdate'
else
    alias update='uv tool upgrade --all'
fi

### MISC ###
alias encrypt='hashify'
alias f='source envify && open "$FOCUS_TRACK"'
alias ffa='cd "$PRIVATE_PROJECTS/freefall" && make app && make doctor && { pkill -x Freefall; sleep 1; command rm -rf /Applications/Freefall.app && ditto app/build/Freefall.app /Applications/Freefall.app && open /Applications/Freefall.app; }'
alias lrr='print_and_copy $BOOKLIST_LINK'
alias localdbs='mysql -h 127.0.0.1 -u root <<< "SHOW DATABASES;"'
alias vskill='yes | killprocess "vsls-agent";yes | killprocess "Code Helper (Renderer)"'
alias telegram_deleter='av && $PRIVATE_PROJECTS/telegram-deleter/src/telegram_deleter.sh && dv'
alias judocuftp='lftp -e "open sftp://judocu"'
alias oc='$OPENCODE_PATH && make opencode'
alias obspanel='"$OPENCODE_PATH/obs/panel"'
