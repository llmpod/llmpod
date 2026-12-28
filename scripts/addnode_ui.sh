# Docker、udocker 和自动选择共用的交互层。由引导端点内联，不读脚本 stdin。
# ui_run 仅在持有 /dev/tty 时调用，返回前恢复终端，安装命令仍使用原来的错误处理。
size() {
    local n m
    if read -r n m < <(stty size 2>/dev/null) && (( n > 0 && m > 0 )); then
        rows=$n; columns=$m
    fi
}
restore() {
    if [[ -n $tty_state ]]; then
        stty "$tty_state" <&3 2>/dev/null || :
        # 保留最后一帧，去掉按键提示，让 shell 从正文下一行继续。
        printf '\r'
        if (( cursor_offset > content_end )); then
            printf '\e[%dA' "$((cursor_offset-content_end))"
        elif (( cursor_offset < content_end )); then
            printf '\e[%dB' "$((content_end-cursor_offset))"
        fi
        printf '\e[J\e[0m\e[?2004l\e[?25h'
    fi
}
detect_devices() {
    local devices='' line file card name memory pci
    if command -v nvidia-smi >/dev/null; then
        devices=$(timeout 4 nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits 2>/dev/null |
            awk -F ', *' 'NF==3 && $1 ~ /[a-zA-Z]/ {
                model=$1; if ($2 ~ /^[0-9]+$/) model=model sprintf(" %.1f GiB", $2/1024)
                print model " · 驱动 " $3
            }')
        [[ $devices ]] || cpu_reason='NVIDIA 驱动未响应或无可见 GPU'
    fi
    if command -v npu-smi >/dev/null; then
        line=$(timeout 4 npu-smi info 2>/dev/null |
            awk -v visible="${ASCEND_VISIBLE_DEVICES:-}" '
            /Version:/ {for(i=1;i<NF;i++) if ($i=="Version:") driver=$(i+1)}
            $1=="|" && $2~/^[0-9]+$/ && $3~/[[:alpha:]]/ && $4=="|" {model=$3; next}
            model && $1=="|" && $2~/^[0-9]+$/ && $3~/^[0-9]+$/ && $4=="|" {
                if (visible ~ /^[0-9,]+$/ && !index("," visible ",", "," $3 ",")) {model="";next}
                if (!seen[$3]++) {
                    desc=model
                    if ($(NF-1)+0>0 && $(NF-2)=="/") desc=desc sprintf(" %.1f GiB",$(NF-1)/1024)
                    if (driver) desc=desc " · 驱动 " driver
                    print desc
                }
                model=""
            }')
        if [[ $line ]]; then devices+=$'\n'"$line"
        else cpu_reason='npu-smi 未返回可识别的 NPU'; fi
    fi
    for file in /sys/class/drm/card[0-9]*/device/vendor; do
        [[ -r $file && $(<"$file") == 0x1002 ]] || continue
        card=${file%/vendor}
        if [[ ! -r /dev/kfd || ! -w /dev/kfd ]]; then
            cpu_reason='AMD 计算设备 /dev/kfd 不可用'
            continue
        fi
        name='AMD GPU'
        if [[ -s $card/product_name ]]; then name="AMD $(<"$card/product_name")"; fi
        if [[ -r $card/mem_info_vram_total ]]; then
            memory=$(<"$card/mem_info_vram_total")
            [[ $memory =~ ^[0-9]+$ ]] && name+=" $((memory/1073741824)) GiB"
        fi
        devices+=$'\n'"$name"
    done
    if [[ -n $devices ]]; then
        if [[ $cpu_reason ]]; then printf '  %s\n' "$cpu_reason"; cpu_reason=''; fi
        printf '%s\n' "$devices" | LC_ALL=C tr -d '\000-\011\013-\037\177' |
            awk 'NF {if(!count[$0]++) models[++n]=$0} END {for(i=1;i<=n;i++) printf "  %s%s\n", (count[models[i]]>1 ? count[models[i]] " × " : ""), models[i]}'
    else
        pci=$(timeout 2 lspci -nn 2>/dev/null | grep -Ei 'VGA compatible|3D controller|Display controller|Processing accelerators' | cut -d' ' -f2- | sort -u | head -3)
        if [[ $pci ]]; then
            printf '  PCI 设备（驱动未确认）\n%s\n' "$pci"
            : "${cpu_reason:=未确认加速设备可用，请检查驱动}"
        fi
        : "${cpu_reason:=未检测到可用的 GPU 或 NPU}"
    fi
}
show_environment() {
    local cores memory
    cores=$(nproc 2>/dev/null)
    memory=$(awk '/^MemTotal:/ {printf "%.1f GiB", $2/1048576}' /proc/meminfo 2>/dev/null)
    printf '  CPU %s 线程 · 内存 %s\n' "${cores:-未知}" "${memory:-未知}"
    detect_devices
    if [[ $cpu_reason ]]; then printf '  %s\n' "$cpu_reason"; fi
}
detect_addresses() {
    local dev addr
    local -a virtual_names=() virtual_ips=()
    while read -r dev addr; do
        dev=${dev%%@*}
        valid_ipv4 "$addr" || continue
        [[ $dev =~ ^[a-zA-Z0-9_.:-]+$ ]] || continue
        case $dev in
            lo|docker*|br-*|veth*) continue ;;
            virbr*|kube*|cni*|flannel*|calico*|tunl*|cbr0*)
                virtual_names+=("$dev"); virtual_ips+=("$addr") ;;
            *) cards+=("$dev"); ips+=("$addr") ;;
        esac
    done < <(if command -v ip >/dev/null; then
        ip -o -4 addr show scope global 2>/dev/null | awk '{split($4,a,"/"); print $2,a[1]}'
    else
        hostname -I 2>/dev/null | awk '{for(i=1;i<=NF;i++) print "IPv4",$i}'
    fi)
    virtual_start=${#ips[@]}
    cards+=("${virtual_names[@]}"); ips+=("${virtual_ips[@]}")
    manual=${#ips[@]}
}

# 从当前命令下方开始绘制，保留终端原有内容和滚动历史。
line() {
    frame+="$1"
    frame+=$'\e[K'
    frame+=$'\r\n'
    (( ++lineno ))
}
width_of() {
    # 按 Unicode 码点判断宽度，避免 Bash 字符范围受 LC_COLLATE 排序规则影响。
    local cp
    printf -v cp '%d' "'$1"
    if (( (cp >= 0x3000 && cp <= 0x30ff) ||
          (cp >= 0x3400 && cp <= 0x4dbf) ||
          (cp >= 0x4e00 && cp <= 0x9fff) ||
          (cp >= 0xac00 && cp <= 0xd7a3) ||
          (cp >= 0xff01 && cp <= 0xff5e) )); then
        width=2
    else
        width=1
    fi
}
measure() {
    local s=$1 style i width
    for style in "$accent" "$reset" "$soft" "$strong" "$green" "$warn"; do
        if [[ -n $style ]]; then s=${s//"$style"/}; fi
    done
    cells=0
    for ((i=0; i<${#s}; i++)); do
        width_of "${s:i:1}"
        ((cells+=width))
    done
}
border() {
    local prefix=$1 suffix=$2 pad cells
    measure "$prefix$suffix"
    printf -v pad '%*s' "$((box-cells))" ''
    line "$accent$prefix${pad// /─}$suffix$reset"
}
box_line() {
    # 用左边框替换原来的第一列空格，编辑光标的坐标不变。
    local text=${1:1} pad cells width i
    # 窄终端的提示、设备描述和报错也必须留在框内。
    measure "$text"
    if (( cells > box-2 )); then
        for i in "$accent" "$reset" "$soft" "$strong" "$green" "$warn"; do
            if [[ $i ]]; then text=${text//"$i"/}; fi
        done
        cells=0
        for ((i=0; i<${#text}; i++)); do
            width_of "${text:i:1}"
            (( cells+width <= box-3 )) || break
            (( cells+=width ))
        done
        text="${text:0:i}…"
    fi
    measure "$text"
    printf -v pad '%*s' "$((box-2-cells))" ''
    line "${accent}│${reset}$text$pad${accent}│${reset}"
}
# 在单行内横向滚动长路径，留出一列给行尾光标。
fit_value() {
    local s=$1 pos=$2 max=$((box-19)) left right used=0 width=1
    (( max >= 5 )) || max=5
    left=$pos
    while (( left > 0 )); do
        width_of "${s:left-1:1}"
        (( used + width <= max - 1 )) || break
        (( used+=width, --left ))
    done
    value_col=$((17+used))
    right=$pos
    while (( right < ${#s} )); do
        width_of "${s:right:1}"
        (( used + width <= max )) || break
        (( used+=width, ++right ))
    done
    shown=${s:left:right-left}
    if (( left )); then shown="…${shown:1}"; width_of "${s:left:1}"; ((value_col-=width-1)); fi
    if (( right < ${#s} )); then
        if (( pos == 0 && !editing )) && [[ $s == /* ]]; then
            local last=$((max / 4)) first=$((max / 4 - 1))
            shown="${s:0:first}…${s: -last}"
        else shown+='…'; fi
    fi
}
choice() {
    if (( $1 == $2 )); then box_line "  ${accent}❯ $3${reset}"; else box_line "    $3"; fi
}
address_menu() {
    local i label shown value_col start=0 display max_name prefix
    if [[ $network == tunnel ]]; then
        box_line '  隧道模式下，多机 PP 仍需节点互通。'
        box_line '  请选择其他节点可直连的本机 IP。'
    else
        box_line '  选择网关和其他节点可达的本机 IP'
    fi
    if (( recovering )); then
        box_line "  原地址 ${NODE_IP:-未设置}，请确认"
    else
        box_line ''
    fi
    display=$((rows-14))
    (( display > 0 )) || display=1
    if (( ip_focus >= display )); then start=$((ip_focus-display+1)); fi
    if (( start+display > manual )); then start=$((manual-display)); fi
    (( start >= 0 )) || start=0
    for ((i=start; i<manual && i<start+display; i++)); do
        prefix='网卡'
        if (( i >= virtual_start )); then prefix='虚拟'; fi
        max_name=$((box-17-${#ips[i]}))
        if (( max_name < 5 )); then max_name=5; fi
        label=${cards[i]}
        if (( ${#label} > max_name )); then label="${label:0:max_name-1}…"; fi
        choice "$i" "$ip_focus" "$((i+1))) $prefix $label  ${ips[i]}"
    done
    if (( editing )); then
        cursor_row=$((lineno+1))
        fit_value "$buffer" "$position"; cursor_col=$value_col
        box_line "  ${accent}✎ 互联 IPv4   ${reset}$strong$shown$reset"
        if [[ -n $error ]]; then box_line "  $warn$error$reset"; fi
        hint='↵ 开始安装    Esc 返回'
    else
        choice "$manual" "$ip_focus" "$((manual+1))) 手动输入 IP…${manual_ip:+ $manual_ip}"
        hint='↑↓ 选择   ↵ 开始安装   Esc 返回'
        if (( ip_focus == manual )); then hint='↑↓ 或数字选择    ↵ 输入 IP'; fi
    fi
}
configuration() {
    local n ref label value mark tone shown
    local summary="$title · 集群 $CLUSTER_ID"
    if (( cpu_only )); then summary+=' · CPU 模式'; fi
    box_line "  ${soft}$summary${reset}"
    box_line ''
    for n in "${!names[@]}"; do
        ref=${names[n]}; label=${labels[n]}; value=${!ref:-无}
        mark=' '; tone=''
        if (( focus == n )); then
            mark='❯'; tone=$accent
        fi
        if [[ $ref == access ]] && (( selecting_mode )); then
            if [[ $pending == direct ]]; then
                box_line "  ${accent}❯ $label    [直连]${reset}  隧道"
                box_line '      网关直连节点的推理端口'
            else
                box_line "  ${accent}❯ $label${reset}    直连  ${accent}[隧道]${reset}"
                box_line '      节点主动连接网关，适合 NAT'
            fi
        elif (( focus == n && editing )); then
            mark='✎'; cursor_row=$((lineno+1))
            fit_value "$buffer" "$position"; cursor_col=$value_col
            box_line "  $tone$mark $label    ${reset}${strong}$shown${reset}"
        else
            fit_value "$value" 0
            box_line "  $tone$mark $label    $shown${reset}"
        fi
    done
    if (( recovering )); then
        hint='↵ 确认恢复地址    Esc 返回'
    elif (( selecting_mode )); then
        hint='←→ 切换    ↵ 保存    Esc 取消'
    elif (( editing )); then
        hint='↵ 保存    Esc 取消'
    elif [[ ${names[focus]} == access && $alternate ]]; then
        hint='↑↓ 选择    u 切换    ↵ 下一步'
    else
        hint='↑↓ 选择    u 修改    ↵ 下一步'
    fi
    if [[ -n $error ]]; then box_line "  $warn$error$reset"; fi
}
draw() {
    if (( resized )); then resized=0; size; fi
    local frame='' hint='' lineno=0 cursor_row=0 cursor_col=0 part box=$((columns-1))
    local start=$'\r' finish='' body box_end
    (( box <= 64 )) || box=64
    (( box >= 37 )) || box=37
    case $page in
        cpu) part='设备检测' ;;
        mode) part='1/4  选择安装方式' ;;
        config) part='2/4  确认配置' ;;
        address) part='3/4  选择互联 IP' ;;
        install) part='4/4  安装节点' ;;
    esac
    border "╭─ ◇ $part " '╮'
    case $page in
        cpu)
            box_line "  ${warn}$cpu_reason${reset}"
            box_line '  是否以 CPU 模式接入？'
            box_line ''
            choice 0 "$cpu_focus" '退出安装'
            choice 1 "$cpu_focus" '以 CPU 模式继续'
            hint='↑↓ 选择    ↵ 确认' ;;
        mode)
            choice 0 "$focus" "$docker_label"
            choice 1 "$focus" "$native_label"
            if (( focus < 0 )); then hint='无默认项，请按 ↑↓ 或数字选择'
            else hint='↑↓ 选择    ↵ 确认'; fi ;;
        config) configuration ;;
        address) address_menu ;;
        install)
            box_line "  $title · $access · 集群 $CLUSTER_ID"
            box_line "  节点名称  $node"
            box_line "  互联 IP   ${NODE_IP:-自动检测}"
            if (( cpu_only )); then box_line '  设备      CPU 模式'; fi ;;
    esac
    border '╰' '╯'
    box_end=$lineno
    body=$lineno
    if [[ -n $hint ]]; then line ''; line "  ${soft}$hint${reset}"; fi
    # 只退回上次绘制的首行。编辑时光标停在输入框内，不能按整帧高度回退。
    if (( last_box > columns && columns >= 38 )); then
        # 终端缩窄后，原有框线和框内各行会自动折行。
        (( cursor_offset+=box_above+edit_column/columns ))
    fi
    if (( cursor_offset )); then printf -v start '\r\e[%dA' "$cursor_offset"; fi
    if (( columns < 38 || rows <= lineno )); then
        small=1
        printf '\e[?25l%s\e[J请放大终端窗口' "$start"
        cursor_offset=0 content_end=0 last_box=0
        return
    fi
    small=0
    content_end=$body
    cursor_offset=$lineno
    last_box=$box box_above=$box_end edit_column=0
    if (( cursor_row )); then
        cursor_offset=$((cursor_row-1))
        box_above=$cursor_offset edit_column=$((cursor_col-1))
        printf -v finish '\e[%dA\e[%dG\e[?25h' "$((lineno-cursor_offset))" "$cursor_col"
    fi
    printf '\e[?25l%s\e[J%s%s' "$start" "$frame" "$finish"
}

read_key() {
    local tail='' c
    key=unknown
    # Bash 在阻塞读期间可能延迟处理窗口大小变化。
    until IFS= read -rsn1 -t 0.3 raw; do
        (( $? > 128 )) || exit 1
        if (( resized )); then draw; fi
    done
    if (( resized )); then draw; fi
    case $raw in
        $'\e')
            if ! IFS= read -rsn1 -t 0.14 c; then key=esc; return; fi
            [[ $c == '[' || $c == O ]] || return
            while (( ${#tail} < 18 )); do
                IFS= read -rsn1 -t 0.14 c || return
                tail+=$c
                case $c in [0-9]|';'|'?') continue ;; *) break ;; esac
            done
            case $tail in
                *A|Z) key=up ;; *B) key=down ;; *C) key=right ;; *D) key=left ;;
                H|1~|7~) key=home ;; F|4~|8~) key=end ;; 3~) key=delete ;;
                200~) key=paste ;; 201~) key=paste_end ;;
            esac ;;
        ''|$'\r') key=enter ;;
        $'\x7f'|$'\x08') key=erase ;;
        $'\x15') key=clear ;;
        $'\x01') key=home ;;
        $'\x05') key=end ;;
        $'\x0b') key=cut ;;
        $'\x04') key=eof ;;
        $'\t') key=down ;;
        [[:cntrl:]]) ;;
        *) key=text ;;
    esac
}
begin_edit() {
    local ref=${names[focus]}
    error=''
    if [[ $ref == access ]]; then
        if [[ -z $alternate ]]; then error='此命令的接入模式已固定'; return; fi
        pending=$network
        selecting_mode=1
        return
    fi
    buffer=${!ref}
    position=${#buffer}
    editing=1; error=''
}
valid_path() {
    [[ $1 == /* && $1 != / && $1 != *:* && $1 != *'//'* && $1/ != *'/../'* && $1/ != *'/./'* ]]
}
save_edit() {
    local ref=${names[focus]} next=$buffer new_root=$home models=$native_models images=$ui_repo
    if [[ $page == address ]]; then
        if ! valid_ipv4 "$next"; then error='请输入有效的互联 IPv4 地址'; return; fi
        manual_ip=$next
        editing=0
        NODE_IP=$next; finished=1
        return
    fi
    case $ref in
        node) [[ $next =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}$ ]] || error='请用字母或数字开头，可含 . _ -' ;;
        image) [[ $next =~ ^[a-zA-Z0-9][a-zA-Z0-9._/:@-]{0,255}$ ]] || error='请检查镜像名称' ;;
        container) [[ $next =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$ ]] || error='请检查容器名称' ;;
        volume) valid_host_path "$next" || error='请填写卷名或绝对路径' ;;
        mounts)
            local -a specs=()
            local spec
            read -ra specs <<< "$next"
            (( ${#specs[@]} <= 16 )) || error='额外挂载最多 16 项'
            for spec in "${specs[@]}"; do valid_mount "$spec" || error='请检查挂载路径和格式'; done ;;
        docker_models) valid_abs_path "$next" || error='请填写有效的绝对路径' ;;
        home|ui_repo|native_models)
            next=${next%/}
            if ! valid_path "$next"; then error='请填写独立的绝对路径'; return; fi
            case $ref in
                home)
                    new_root=$next
                    if [[ $images == "$home/udocker" ]]; then images=$next/udocker; fi
                    if [[ $models == "$home/models" ]]; then models=$next/models; fi ;;
                ui_repo) images=$next ;;
                native_models) models=$next ;;
            esac
            if [[ $images/ == "$models/"* || $models/ == "$images/"* || $new_root/ == "$images/"* || $new_root/ == "$models/"* ]]; then
                error='目录冲突，请检查路径'
            fi ;;
    esac
    [[ -z $error ]] || return
    if [[ $ref == home ]]; then ui_repo=$images; native_models=$models; fi
    printf -v "$ref" '%s' "$next"
    editing=0
}
edit_key() {
    error=''
    case $key in
        enter) save_edit ;;
        esc) editing=0 ;;
        left) if (( position )); then (( --position )); fi ;;
        right) if (( position < ${#buffer} )); then (( ++position )); fi ;;
        home) position=0 ;;
        end) position=${#buffer} ;;
        clear) buffer=''; position=0 ;;
        cut) buffer=${buffer:0:position} ;;
        erase) if (( position )); then (( --position )); buffer="${buffer:0:position}${buffer:position+1}"; fi ;;
        delete|eof) buffer="${buffer:0:position}${buffer:position+1}" ;;
        text)
            if (( ${#buffer} < 1024 )); then
                buffer="${buffer:0:position}$raw${buffer:position}"
                (( ++position ))
            else error='内容过长'; fi ;;
    esac
}
valid_ipv4() {
    local ip="$1" o x
    [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
    IFS='.' read -r -a o <<< "$ip"
    for x in "${o[@]}"; do
        # 前导零在不同解析器中的含义不一致。
        [[ "$x" =~ ^0[0-9]+$ ]] && return 1
        [ "$x" -gt 255 ] && return 1
    done
    # 地址范围须与 node_addr.py 和 bootstrap_params.py 的校验一致。
    [ "${o[0]}" -eq 0 ] && return 1
    [ "${o[0]}" -eq 127 ] && return 1
    [ "${o[0]}" -eq 169 ] && [ "${o[1]}" -eq 254 ] && return 1
    [ "${o[0]}" -ge 224 ] && return 1
    return 0
}
next_choice() {
    local idx=$1 n=$2
    case $key in
        up) selected=$(( (idx+n-1)%n )) ;;
        down) selected=$(( (idx+1)%n )) ;;
        home) selected=0 ;;
        end) selected=$((n-1)) ;;
        *) selected=$idx ;;
    esac
}
accept_ip() {
    if (( ip_focus == manual )); then
        buffer=$manual_ip
        position=${#buffer}
        editing=1; error=''
    else
        NODE_IP=${ips[ip_focus]}; finished=1
    fi
}

ui_run() {
    local -
    # 键盘编辑中的算术表达式和空值测试可返回 1。作用域只覆盖菜单。
    set +e
    local recovering=${2:-0} mode=$1 page=config focus=0 finished=0 resized=0 pasting=0 small=0
    local cpu_focus=0 cpu_reason='' cpu_only=0 selecting_mode=0 pending='' error=''
    local editing=0 buffer='' position=0 key raw selected i
    local columns=80 rows=24 cursor_offset=0 content_end=0 last_box=0 box_above=0 edit_column=0
    local accent='' reset='' soft='' green='' warn='' strong='' tty_state=''
    local -a names labels ips=() cards=()
    local ip_focus=0 manual=0 manual_ip='' virtual_start=0
    local title node=${NODE_NAME:-} network=${NETWORK_MODE:-direct} access=直连 alternate=${ALTERNATE_TOKEN:-}
    local home=${root:-} ui_repo=${store:-} native_models=${model:-}
    local image=${IMAGE:-} container=${CONTAINER_NAME:-} volume=${DATA_VOLUME:-}
    local docker_models=${MODEL_HOST_DIR:-} mounts=${EXTRA_MOUNTS_SPEC:-}
    local LC_ALL=${LC_ALL:-${LANG:-C.UTF-8}}
    if [[ $(locale charmap 2>/dev/null) != UTF-8 ]]; then LC_ALL=C.UTF-8; fi
    [[ $network == direct ]] || access=隧道
    if [[ $mode == auto ]]; then
        if [[ ! -v LLMPOD_MENU_CPU_REASON ]]; then
            show_environment
            export LLMPOD_MENU_CPU_REASON=$cpu_reason
        fi
        page=mode
        case $recommended in
            1) focus=0 ;;
            2) focus=1 ;;
            *) focus=-1 ;;
        esac
    else
        if [[ ${LLMPOD_AUTO_MENU:-} != 1 ]]; then
            printf 'Linux %s · UID %s · PID 1 为 %s\n' "$(uname -m)" "$EUID" "$(cat /proc/1/comm)"
            show_environment
        else
            cpu_reason=${LLMPOD_MENU_CPU_REASON:-}
        fi
        if [[ $mode == docker ]]; then
            title=Docker
            cpu_reason=''
            labels=(节点名称 接入模式 节点镜像 容器名称 '数据卷  ' 模型目录 额外挂载)
            names=(node access image container volume docker_models mounts)
            if [[ $DEVICE_SUMMARY == CPU-only* ]]; then cpu_reason='未检测到可用的 GPU 或 NPU'; fi
        else
            title=udocker
            labels=(节点名称 接入模式 安装目录 镜像目录 模型目录)
            names=(node access home ui_repo native_models)
            if (( recovering )); then cpu_reason=''; focus=-1; fi
            if [[ -r /proc/sys/kernel/yama/ptrace_scope ]] && (( $(</proc/sys/kernel/yama/ptrace_scope) >= 2 )); then
                echo '当前内核限制进程跟踪，udocker 的 P1/P2 可能不可用，启动时将实测。'
            fi
        fi
        if [[ $cpu_reason ]]; then page=cpu; fi
        detect_addresses
        if [[ $NODE_IP ]]; then
            # 恢复时旧地址可能已随算力容器释放，优先选择仍在本机的地址。
            if (( !recovering )); then manual_ip=$NODE_IP; ip_focus=$manual; fi
            for i in "${!ips[@]}"; do
                if [[ ${ips[i]} == "$NODE_IP" ]]; then ip_focus=$i; manual_ip=''; break; fi
            done
        fi
    fi
    tty_state=$(stty -g) || exit 1
    trap restore EXIT
    trap 'exit 130' INT TERM HUP
    size
    stty -echo -icanon -ixon min 1 time 0 || exit 1
    printf '\e[?25l\e[?2004h'
    if [[ -z ${NO_COLOR:-} ]]; then
        accent=$'\e[1;36m'; soft=$'\e[2m'; green=$'\e[1;32m'; strong=$'\e[1m'
        reset=$'\e[0m'; warn=$'\e[33m'
    fi
    trap 'resized=1' WINCH
    while (( !finished )); do
        if (( !pasting )); then draw; fi
        read_key
        if (( small )); then
            if [[ $key == esc || $raw == q ]]; then exit 1; fi
            continue
        fi
        if [[ $key == paste ]]; then pasting=1; continue; fi
        if [[ $key == paste_end ]]; then pasting=0; continue; fi
        if (( pasting )) && { (( !editing )) || [[ $key != text ]]; }; then continue; fi
        if (( selecting_mode )); then
            case $key in
                left|right|up|down)
                    if [[ $pending == direct ]]; then pending=tunnel; else pending=direct; fi ;;
                enter)
                    network=$pending
                    if [[ $network == direct ]]; then access=直连; else access=隧道; fi
                    selecting_mode=0 ;;
                esc) selecting_mode=0 ;;
            esac
            continue
        fi
        if (( editing )); then edit_key; continue; fi
        if [[ $key == text ]]; then
            case $raw in
                q|Q) exit 1 ;;
                j|J) key=down ;; k|K) key=up ;;
                u|U) key=edit ;;
                [1-9]) key=number ;;
            esac
        fi
        if [[ $key == eof ]]; then exit 1; fi
        case $page in
            cpu)
                next_choice "$cpu_focus" 2
                cpu_focus=$selected
                case $key in
                    esc) exit 1 ;;
                    text)
                        case $raw in n|N) exit 1 ;; y|Y) cpu_focus=1 ;; *) continue ;; esac ;;
                    enter) (( cpu_focus )) || exit 1 ;;
                    *) continue ;;
                esac
                cpu_only=1
                page=config ;;
            mode)
                if (( focus < 0 )) && [[ $key == up ]]; then
                    focus=1
                else
                    next_choice "$focus" 2
                    focus=$selected
                fi
                case $key in
                    number) (( raw <= 2 )) || continue; focus=$((raw-1)) ;;
                    enter|right) ;;
                    esc) exit 1 ;;
                    *) continue ;;
                esac
                if (( focus < 0 || focus == 0 && !docker_ok || focus == 1 && !native_ok )); then continue; fi
                choice=$((focus+1)); finished=1 ;;
            config)
                error=''
                if (( recovering )) && [[ $key != left && $key != esc && $key != enter ]]; then continue; fi
                next_choice "$focus" "${#names[@]}"
                focus=$selected
                case $key in
                    esc|left) if [[ ${LLMPOD_AUTO_MENU:-} == 1 ]]; then exit 83; fi; exit 1 ;;
                    number) if (( raw <= ${#names[@]} )); then focus=$((raw-1)); begin_edit; fi ;;
                    edit|right) begin_edit ;;
                    enter)
                        if (( !recovering )) && [[ ! $node =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}$ ]]; then
                            error='请修改节点名称'; focus=0; continue
                        fi
                        # 脱离固定宽度的菜单完整打印路径，由终端自动换行，Esc 可返回修改。
                        if [[ $mode == udocker ]]; then
                            printf '\r\n安装目录  %s\r\n镜像目录  %s\r\n模型目录  %s\r\n' "$home" "$ui_repo" "$native_models"
                            cursor_offset=0 last_box=0
                        fi
                        page=address ;;
                esac ;;
            address)
                next_choice "$ip_focus" "$((manual+1))"
                ip_focus=$selected
                case $key in
                    esc|left) page=config; focus=1; if (( recovering )); then focus=-1; fi ;;
                    enter) accept_ip ;;
                    number) if (( raw <= manual+1 )); then ip_focus=$((raw-1)); accept_ip; fi ;;
                esac ;;
        esac
    done

    if [[ $mode != auto ]]; then page=install; draw; fi
    restore
    trap - EXIT INT TERM HUP WINCH
    if [[ $mode == auto ]]; then return 0; fi
    NODE_NAME=$node
    NETWORK_MODE=$network
    CPU_ONLY=$cpu_only
    if [[ $mode == docker ]]; then
        IMAGE=$image CONTAINER_NAME=$container DATA_VOLUME=$volume
        MODEL_HOST_DIR=$docker_models EXTRA_MOUNTS_SPEC=$mounts
    else
        root=$home store=$ui_repo model=$native_models
    fi
    return 0
}
