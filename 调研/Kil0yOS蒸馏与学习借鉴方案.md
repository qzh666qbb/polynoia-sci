# Kil0yOS 蒸馏与学习借鉴方案

| 项 | 内容 |
| --- | --- |
| 调研对象 | [SnowLeopard-io/Kil0yOS](https://github.com/SnowLeopard-io/Kil0yOS) —— C/ASM 手写的 x86-64 教学玩具操作系统。**上游为 [Miwafi/Kil0yOS](https://github.com/Miwafi/Kil0yOS)，SnowLeopard-io 仓库是其 fork（GitHub 页面已核实）；用户角色是该 fork 的贡献者，非所有者** |
| 版本 / 许可证 | v2.4.1（2026-06-29 发布，CHANGELOG.md:4）/ **GPL-2.0**（实测 LICENSE 为 GPLv2 全文，非 LGPL/GPLv3） |
| 蒸馏基准 commit | `a247e8b`（2026-06-29，"Release v2.4.1: fix critical FAT32 filesystem bugs"；浅克隆仅含此单提交，更早历史未核实） |
| 调研日期 | 2026-11-16 |
| 蒸馏方法 | 源码级精读：boot/mm/sched/fs/net/shell/core/drivers 全部关键文件逐行或逐函数读（含 Makefile/linker.ld/grub.cfg）；README（中英）与 CHANGELOG 宣称逐条核查；GitHub 仓库描述/ fork 关系在线核实；Polynoia 对照锚点抽查 |
| 对照基准 | Polynoia `feat/tool-approval-modes` 分支（实测当前分支一致） |
| 路径约定 | Kil0yOS 侧均为仓库相对路径（本地浅克隆于 `/tmp/proj-research/repos/Kil0yOS`，临时）；Polynoia 侧相对本仓库根 |

---

## 0. 摘要（TL;DR）

Kil0yOS 是一个**约 8.8k 行 C/ASM 的单体内核教学 OS**：GRUB2 + Multiboot2 引导进入 64 位长模式，前 4 GiB 恒等映射，自带 bitmap 物理页分配器、按需 4 级页表 VMM、FAT32-like 持久化文件系统（ATA PIO+DMA）、round-robin 调度器、SMP 启动、E1000/RTL8139 双网卡 + ARP/IPv4/ICMP/UDP 协议栈、VGA mode 13h 的 TempleOS 风格图形桌面与 21 命令 shell。**64 位口径确凿**（Makefile `-m64`、elf64、boot.asm 长模式切换；fork 仓库描述写 32-bit 是 v2.0.1 迁移前的陈旧文案）。但「微内核」宣称不实（全部组件链接进单一 ring0 内核，无用户态/IPC），且多个子系统**实现真实却无人使用**：`task_create` 全仓库零调用（调度器从不切换）、UDP socket API 零调用、PC speaker 零调用、PMM/VMM 唯一消费者是 >4 GiB ACPI 表读取；**DHCP 不存在**（IP 硬编码为 QEMU user-net 默认值），GUI 的 Files/Edit 面板是静态占位文本。

**对 Polynoia 的可借鉴性总判定：极低。** Polynoia 是 Python FastAPI 服务端多 agent 平台，agent 计算外包宿主 CLI，隔离靠 worktree+审批策略（明确非 OS 沙箱），Docker 容器化已明确否决——OS 内核机制（页表/调度/文件系统/网络栈/显卡驱动）**没有任何直接落点**。P0/P1 借鉴项为空（§7），仅存极少数概念层类比（微内核隔离哲学、bitmap 资源池、写新换旧原子发布），且全部已被 Polynoia 现有架构覆盖或明确后置。

**许可证警示：GPL-2.0 与 Polynoia 的 Apache-2.0 不兼容，本仓库任何代码（含片段改写）不可抄入 Polynoia。** 思想/概念不受版权保护，可参考但本文已逐处标注「概念类比，非代码借鉴」。

---

## 1. 项目概览

### 1.1 定位与产品形态

 hobby/教育向操作系统：`make` 产出 GRUB2 可引导 ISO，`make run` 在 QEMU x86_64 里启动（512M 内存、RTL8139 user-net）。产品面 = 文本 shell + `gui` 命令进入的 320x200 图形桌面（含 CAT Viewer 彩蛋面板）。无安装器、无用户态程序、无网络服务，定位是「从零手写一个能跑起来的 64 位 OS」的学习项目，而非可用系统。

### 1.2 规模与交付事实（实测，不抄 README）

| 维度 | 事实 | 备注 |
| --- | --- | --- |
| C 代码 | 7,178 行 / 34 个 `.c` | `src/kernel/` 下 9 个子模块 |
| 汇编 | 467 行 / 3 个 `.asm` | boot.asm 202 / isr.asm 170 / ap_trampoline.asm 95 |
| 头文件 | 1,111 行 / 28 个 `.h` | `include/` 按模块镜像 |
| 模块 | core(6c+2asm) · mm(1) · drivers(9) · fs(2) · lib(2) · shell(2) · sched(1) · timer(1) · net(8) | Makefile:12-72 分组 |
| 驱动清单 | vga · keyboard · mouse · disk(ATA) · pci · power(ACPI) · rtc · speaker · device(管理器) + 网卡 e1000/rtl8139 | speaker 与 device 管理器见 §3/§5 |
| 最大文件 | shell.c 1223 行 · fs.c 1168 行 · memory.c 493 行 | fs 是打磨最多的模块 |
| 测试 / CI | **无**（无 tests/、无 .github/、无任何测试框架） | 质量保障仅 `-Wall -Wextra`（Makefile:7） |
| 版本跨度 | CHANGELOG 记 v1.0.5→v2.4.1 共 9 个版本，全部发布于 2026-06-25..29 **五天之内** | 迭代极快，典型冲刺式玩具项目 |

### 1.3 技术栈

| 层级 | 选型 |
| --- | --- |
| 语言/构建 | C11 freestanding（gcc `-m64 -mno-red-zone -mcmodel=large -mno-sse`，Makefile:7）· NASM elf64 · GNU ld + 自定义 linker.ld（加载地址 0x100000） |
| 引导 | GRUB2 + Multiboot2（grub.cfg；boot.asm 头部 8 字节对齐 + entry tag） |
| CPU 架构 | x86-64 长模式 · 4 级页表（boot 用 2MB 大页）· 64 位 GDT/IDT · 8259 PIC · PIT 100Hz · LAPIC INIT-SIPI-SIPI（SMP） |
| 存储 | ATA PIO + Bus Master DMA（单扇区 PRDT，自动回退 PIO）· FAT32-like fs |
| 显示/输入 | VGA 文本 80x25 + mode 13h 320x200 256 色（直接寄存器编程）· PS/2 键盘/鼠标 |
| 网络 | PCI 枚举 · E1000（MMIO）/ RTL8139（PIO）· Ethernet/ARP/IPv4/ICMP/UDP，**无 TCP、无 DHCP** |
| 电源 | ACPI RSDP/RSDT/XSDT/FADT/MADT 解析，**无 AML 解释器**（关机靠 SLP_TYP 穷举） |
| 运行环境 | QEMU x86_64（`make run`，Makefile:115-116）；README 提及 VirtualBox 兼容修复 |

### 1.4 版本治理

CHANGELOG.md 声明遵循 Keep a Changelog + SemVer，且**修复记录写到根因级**（如 double-EOI 损坏 PIC 状态、XSDT 64 位指针截断、FAT 链更新覆盖 EOC，CHANGELOG.md:8,36-37,74）——这是该仓库最突出的工程纪律。但版本号硬编码三处（main.c:72、shell.c:415、shell.c:759），无单一事实源；无 git tag（浅克隆单提交，未核实远端 tag）；无 CI、无测试、无发布流程。**有 changelog 纪律，无质量门禁。**

---

## 2. 总体架构

### 2.1 分层

```mermaid
flowchart TB
    BOOT["boot.asm: Multiboot2 头 → 32位入口 → 2MB大页恒等映射前4GiB<br/>→ PAE/EFER.LME/PG → 64位GDT far jump → kernel_main"]
    subgraph CORE["core (ring0, 单一 kernel.bin)"]
        C1["main.c 启动序列 + klog"]
        C2["gdt.c / idt.c / isr.asm / isr.c / interrupts.c(8259)"]
        C3["smp.c + ap_trampoline.asm (MADT/INIT-SIPI-SIPI)"]
    end
    subgraph MM["mm/memory.c"]
        M1["PMM bitmap 4KiB 页框分配"]
        M2["VMM 按需4级页表 map/unmap/get_phys"]
        M3["legacy heap: kmalloc/kfree 首适应链表"]
        M4["PANIC/ASSERT (串口+VGA)"]
    end
    subgraph DRV["drivers + timer"]
        D1["vga(文本+13h) · keyboard/mouse(PS/2) · pci · rtc · speaker"]
        D2["disk(ATA PIO+DMA) · power(ACPI) · device(vtable管理器)"]
        D3["pit.c: 100Hz tick + 时间戳 + delay_ms"]
    end
    subgraph FS["fs"]
        F1["fs.c FAT32-like: 内存树+磁盘FAT/目录项"]
        F2["edit.c 全屏文本编辑器"]
    end
    SCHED["sched/scheduler.c: 16任务 round-robin, IRQ0 换 rsp"]
    subgraph NET["net"]
        N1["netif(单接口函数指针) → ethernet → arp/ipv4 → icmp/udp"]
        N2["e1000.c(MMIO环) / rtl8139.c(PIO环)"]
    end
    subgraph SHELL["shell"]
        S1["shell.c: 21命令 + tab补全 + GUI桌面"]
        S2["terminal.c: 文本/GUI 双实现 vtable"]
    end
    LIB["lib: string.c / stdlib.c (freestanding)"]
    BOOT --> CORE --> MM
    CORE --> DRV & SCHED & NET
    DRV --> FS --> SHELL
    SCHED -.IRQ0.-> CORE
    NET --> DRV
    SHELL --> S2
    CORE & MM & FS & NET --> LIB
```

### 2.2 设计原则：微内核宣称 vs 宏内核现实

README 标题自称「microkernel / 微内核」（README.md:4、README.zh.md:4），**实测不成立**：fs/net/驱动/shell/GUI 全部编译链接进同一个 `kernel.bin`（Makefile:74-80），全跑 ring0；GDT 虽定义了用户代码/数据段（gdt.c:26-27、boot.asm:198-199）但**从未进入用户态**；无 IPC、无服务进程、无系统调用接口。实际是**单地址空间宏内核**。仓库内真正存在的抽象只有三层小接口：terminal vtable（terminal.h:7-14）、device vtable（device.c:65-73 仅 disk 注册）、netif 函数指针（netif.c:13-14）。判定：教学项目常见的「微内核」标签误用，诚实记录。

---

## 3. 核心技术蒸馏（逐机制核查 README 宣称）

### 3.1 64 位长模式引导 —— 真实现，32/64 位口径定论

**口径争议**：fork 仓库 GitHub 描述写 "A 32-bit microkernel operating system"（在线核实），上游 Miwafi 描述与 README 均写 64-bit。**定论：64 位**——Makefile:7-8（`-m64`、`-f elf64`）、linker.ld（`elf64-x86-64`）、boot.asm:135-157（PAE→EFER.LME→PG→64 位 GDT far jump）、isr.asm `iretq`。CHANGELOG.md:135-168（v2.0.1）明确记录 32→64 位迁移，fork 描述是迁移前陈旧文案。

**实现**（boot.asm，202 行）：Multiboot2 头（:3-20，8 字节对齐 + type 3 entry tag，修复过 GRUB "unsupported tag" 问题）；32 位下建 PML4→PDPT→PD0..3，用 **2MB 大页**恒等映射前 4 GiB（:95-133）——注意 boot 阶段实际是**三级页表 + 大页**，第 4 级 PT 由 VMM 按需建（§3.2），README「4-level page tables」对 VMM 成立、对 boot 不精确；串口打 'A'/'B' 调试标记（:54-62,168-176）；按 System V ABI 把 Multiboot info 指针经 RDI 传给 kernel_main（:178-185）。

### 3.2 PMM / VMM / 堆 —— 机制真实，使用面极窄，双分配器重叠

- **PMM**（memory.c:154-312）：128KB 静态 bitmap 管 1M 个 4KiB 页（上限 4 GiB，memory.h:27）；默认全保留，解析 Multiboot2 mmap tag 6 释放可用区（:195-235），保留内核镜像（linker 导出 kernel_start/end）、bitmap 自身、低 2MiB（:237-248）；单页 next-fit（:251-267）、连续页全扫描（:269-290）、O(n) 统计（:303-312）。
- **VMM**（memory.c:318-426）：从 CR3 取 PML4，map_page 按需分配 PDPT/PD/PT（:336-375），遇 2MB 大页直接清零覆盖（:360-363，注释 "caller beware"——诚实但危险）；unmap/get_phys 支持 4K 与 2M 大页（:417-418）；改表后重载 CR3 全量刷 TLB（:326-330，无 invlpg 单页失效）。
- **唯一消费者**：`vmm_map_page` 全仓库仅 power.c:91 调用（>4 GiB ACPI 表的固定临时窗口 0xFFFFFFFFC0000000，power.c:81-96）；`pmm_alloc_page` 仅被 VMM 内部调用。**典型 QEMU 512M 运行中 ACPI 表都在 4 GiB 以下，PMM/VMM 几乎不被行使**——机制是真的，但是「备而不用」。
- **堆**（memory.c:24-148）：首适应链表 kmalloc/kfree/kcalloc/krealloc，kfree 带相邻空闲块合并。固定窗口 2MiB-256MiB：main.c:95-96 传入的是**全零 dummy map**，memory_init 的 mmap 选区逻辑（:28-51）永不生效。
- **设计缺陷（诚实指出）**：堆窗口（2MiB 起）与 PMM 可分配区**重叠且无任何协调**——PMM 第一个可分配页就是 0x200000=heap_start。一旦 VMM 真的分配页表（>4 GiB ACPI 场景），会直接踩堆。当前未触发只因 VMM 几乎不用。

### 3.3 调度器 + SMP —— 上下文切换真实但零消费者；SMP 真启动无多处理

- **调度**（scheduler.c，155 行）：静态 16 任务 × 32KiB 栈（scheduler.h:5-6）；新任务栈上合成完整 iretq 中断帧（:38-71，RFLAGS=0x202/CS=0x08/15 GPR）；IRQ0 里 `scheduler_tick` 返回新 rsp，`irq_common_stub` 用 `mov rsp, rax` 完成切换（isr.c:87 + isr.asm:151）——**64 位上下文切换机制是真的**；round-robin 扫描 READY/RUNNING（:103-111）；task_exit 经 `int $32` 主动让出（:124-132）。
- **但 `task_create` 全仓库零调用**（仅头文件声明与自身定义）：运行时永远只有 kernel_main 一个任务，`task_count<=1` 分支直接返回（:96-99），**调度器从不真正切换**。GUI 进程列表恒显示 1 个任务。busy/idle tick 计数（:8-9）喂 GUI CPU 条。
- **SMP**（smp.c 228 行 + ap_trampoline.asm 95 行）：MADT 解析数核（:73-101）、LAPIC ICR 发 INIT-SIPI-SIPI（:166-175）、objcopy 嵌入的 16 位 trampoline 复制到 0x8000 并回填 PML4/栈/入口（:103-114）、AP 经实模式→保护→长模式后重载 GDT/IDT（ap_main :116-126）。**AP 启动后进入 hlt 死循环，不承担任何工作**；AP 利用率硬编码 0（:221-224，注释自认）。`make run` 无 `-smp`，默认单核，SMP 路径需手动加参数才行使。判定：真启动、无多处理。

### 3.4 FAT32-like 文件系统 + 持久化 + ACPI 关机 —— 最扎实的模块，但默认运行无盘

- **格式**（fs.c:396-466）：2MiB 磁盘（4096 扇区，disk.h:7）、1 扇区/簇、单 FAT、32 保留扇区、root_cluster=2、FSInfo 扇区、0xAA55 签名。内存树每目录 32 子项、名字 256 字符，但落盘转 8.3 短名（format_short_name :339）——**长名在磁盘上被截断**，README 未提。
- **写路径**（fs.c:816-910，v2.4.1 重点修复）：先分配新簇链写全部数据 → 更新父目录项 → 全部成功后才改内存状态并释放旧链；任一步失败释放新链、旧文件不损坏——「写新换旧」崩溃一致性，CHANGELOG.md:9 明记。读路径逐簇走链、IO 错误安全中止（:912-949，FAT32_IO_ERROR=0xFFFFFFFF 哨兵，v2.4.1 修复）。
- **持久化**：启动递归加载子目录（fs_load_directory :251-273，v2.4.1 修复）；`shutdown` 命令先 fs_save 再关机（shell.c:303-308）；fs_save 递归重写目录、支持目录簇扩张/收缩、保留 . / ..（fs.c:1022-1168）。**平时写文件即落盘数据簇，目录树整体回写只在关机时**。
- **关键交付事实**：`make run` **不挂任何磁盘**（Makefile:116 仅 `-cdrom`；`disk` 目标 :118-119 生成 disk.img 但 run 不引用）→ 开箱即用的系统**无持久化后端**，root=NULL，ls/cd 等命令退化（前 4 GiB 恒等映射使 NULL 解引用读到低端内存而不触发页 fault，行为未定义但不崩溃）。持久化需手动 `-drive file=disk.img`。README「Persistent filesystem」宣称仅在挂盘时成立。
- **ATA 驱动**（disk.c）：IDENTIFY 探测（:194-232）、Bus Master DMA 单扇区 PRDT + 自动回退 PIO（:131-192,239-241）、PIO 写后 0xE7 cache flush（:286）。
- **ACPI**（power.c）：RSDP 扫 EBDA+BIOS ROM（:109-136）、RSDT/XSDT 双路径（XSDT 64 位指针修复，:154-178）、FADT 校验和（:191）；关机**穷举 SLP_TYP 7..0 × PM1a/PM1b**（:211-233，注释明言无 AML 解释器只能试），全部失败则 cli+hlt（:236-240）。判定：真实现 + 诚实的暴力妥协。

### 3.5 网络栈 + E1000/RTL8139 —— 链路层到 ICMP 真实可用，UDP 休眠，DHCP 不存在

- **栈结构**：netif 单接口（send/poll 函数指针，netif.c:8-30）→ PCI 探测 8139/100E（:47-60）→ ethernet 分用（ethernet.c:6-19）→ ARP（16 项缓存、请求/应答、跨网段走网关、50×2ms 轮询重试，arp.c:91-121）→ IPv4（校验和、DF、**无分片重组**，ipv4.c:52-80）→ ICMP echo 请求/应答 + ping（icmp.c:9-68）/ UDP。
- **DHCP 核查：不存在。** `grep -ri dhcp src include` 零命中；IP/掩码/网关**硬编码** 10.0.2.15/24、gw 10.0.2.2（main.c:134-136，恰为 QEMU user-net 默认值）。README 项目结构列出的 `net.c`、`dhcp.c` 均不存在（实际是 netif.c 等 8 文件）；CHANGELOG 1.0.5 曾有的 DHCP 客户端在 2.4.0「网络栈恢复」时未恢复。**无 TCP**。
- **UDP**（udp.c，110 行）：8 socket、bind/sendto/recvfrom（忙等超时）、单 datagram 接收缓冲满则丢、校验和恒 0——API 完整但**全仓库零调用**（无 shell 命令创建 socket），netstat 只是展示空表。休眠子系统。
- **E1000**（e1000.c，294 行，真 MMIO 驱动）：64 位 BAR 拼接（:182-187）、软复位+链路等待（:190-207，注释 VirtualBox 5s LinkUpDelay）、RA 读 MAC 回写 AV（:209-216）、32 TX/RX 描述符环 + 2048B 缓冲（:224-266）、描述符写后 mfence（:157）、IRQ RXT0 + 发送前轮询兜底双路径（:115-140,146）、TX 完成轮询 TDH（:162-168）。
- **RTL8139**（rtl8139.c，163 行，PIO 驱动）：8K 环形接收缓冲 + CAPR 回绕处理（:51-70）、4 TX 描述符（:84-99）、IRQ 注册（:154-158）。**未设置 poll 回调**（:160-162 只设 send）——`make run` 默认网卡恰是 RTL8139，轮询兜底路径（arp_resolve/icmp_ping 里的 netif_poll）对它为空操作，收包全靠中断。
- 判定：Ethernet/ARP/IPv4/ICMP 真实现，QEMU user-net 下 ping 可用；「网络栈」宣称基本成立但 DHCP 缺失、UDP 休眠、README 结构图陈旧。

### 3.6 mode 13h GUI + PS/2 输入 —— 固定分区桌面，两面板是存根

- **mode 13h**（vga.c:92-152）：长模式下无 BIOS 中断可用，**直接重编程 VGA 全套寄存器**（misc 0x3C2、sequencer 0x3C4、CRTC 0x3D4 25 个、GC 0x3CE、AC 0x3C0），0xA0000 线性帧缓冲（恒等映射内），8x8 位图字体（88front.h）。真实现，非 int 10h 取巧。
- **桌面**（shell.c:729-871）：固定四区布局（顶栏/左 100px 菜单/右内容/底栏），**不是可平铺窗口管理器**——「TempleOS-style tiling」是美学致敬而非 tiling WM。5 面板（:745）：Shell **真**（经 terminal 抽象共享 execute_command，35x19 字符网格缓冲带滚动/颜色，terminal.c:39-97）；Files/Edit **静态占位文本**（:545-554，仅 "Browse and manage files." 等字样，无文件管理/编辑功能）；System **真**（CPU 数/利用率条、PMM 内存条、进程列表，:555-675）；CATs 仅 ASCII "=^._.^="（:676-680）。底栏 RTC 时钟每秒刷新（:684-727）。
- **GUI 无退出路径**：主循环 `while(1)`（:786），循环后的恢复文本模式代码（:864-868）是**不可达死代码**；CHANGELOG 2.2.0 明确移除 q 退出（:101-102）。鼠标仅画 3x3 光标（保存/恢复像素，:850-857），**无点击处理**，导航纯键盘（方向键 0x80-0x83 + Enter）。
- **PS/2 输入**：键盘 scancode 双表（shift/caps/ctrl）+ 扩展键译箭头（keyboard.c:105-147）、256 字节环形缓冲；鼠标 3 字节包协议 + 光标绘制（mouse.c）。真实现。

### 3.7 中断 / 异常 / 日志 —— IRQ 路径真实，CPU 异常处理缺失

32 ISR + 16 IRQ 门（isr.c:20-68）、8259 重映射 0x20/0x28（interrupts.c:12-26）、15 GPR push/pop + iretq（isr.asm:93-170）。**`isr_handler` 是 no-op**（isr.c:72-75）：页 fault/GENERAL protection/双 fault 等 CPU 异常静默返回 → 重执行 fault 指令 → 死循环；PANIC/ASSERT（memory.c:460-493）仅被 VMM OOM 调用，异常向量未接 panic。double-EOI 修复有注释钉根因（isr.c:89-92，CHANGELOG 2.4.0）。PIT 100Hz + pit_ticks + klog Linux 风格 `[sec.usec]` 时间戳双写 VGA/串口（main.c:56-63、pit.c:14-47）；pit_delay_ms 锁存计数器轮询（pit.c:73-90）。

---

## 4. 核心功能蒸馏（实际可用性）

### 4.1 文本 shell（21 命令，shell.c:53-76）

| 类别 | 命令 | 可用性 |
| --- | --- | --- |
| 文件 | ls/cd/pwd/mkdir/rm/touch/cat/edit | 真（依赖磁盘；mkdir 支持路径式 `mkdir subdir/file`，resolve_parent_and_name fs.c:616-637） |
| 文本 | echo（支持 `>` 重定向写文件，:218-301）· edit 全屏编辑器（256 行×256 字符，Ctrl+S 保存/Ctrl+X 退出，edit.c:24,286-292） | 真 |
| 系统 | clear/whoami(恒 root，:409-412)/version/help/date/time(RTC)/shutdown(fs_save+ACPI) | 真 |
| 图形 | gfx（彩条测试，q 退出，:475-489）· gui（永久桌面，§3.6） | 真/受限 |
| 网络 | ping/ifconfig/netstat（§4.3） | 真 |
| 交互 | **tab 补全**（命令+路径，最长公共前缀，:1065-1190，README 未提） | 真 |

无管道、无引号解析（strtok 空格分词）、无脚本、无环境变量。

### 4.2 GUI 面板可用性

| 面板 | 判定 | 证据 |
| --- | --- | --- |
| Shell | 真实现（与文本 shell 同一 execute_command） | shell.c:540-544,513-530 |
| Files | **存根**（静态文字） | shell.c:545-549 |
| Edit | **存根**（静态文字） | shell.c:550-554 |
| System | 真实现（CPU/内存/进程实时刷新） | shell.c:555-675,791-797 |
| CATs | 彩蛋（ASCII 猫） | shell.c:676-680 |

### 4.3 网络命令

ping 真（4 包 ×1s 超时 + 统计，shell.c:933-971）；ifconfig 显示硬编码 IP/MAC（:905-931）；netstat = ARP 缓存 + UDP socket 表（:973-1021）。**README 宣称的 `net`（wire/chknic/status）命令不存在**——2.4.0 恢复网络栈时改为 ifconfig/netstat（CHANGELOG.md:26），README Commands 节陈旧。

---

## 5. 设计哲学与工程亮点（教育/玩具定位的诚实评价）

1. **terminal vtable 是全仓库最干净的抽象**（terminal.h:7-14）：putchar/puts/set_color/clear + priv 五元接口，文本实现直通 VGA、GUI 实现写字符网格；shell.c:23-26 用宏把全部命令输出重定向到当前 terminal——**同一份命令逻辑双端复用**，GUI shell 不是重写而是换渲染后端。小而正确的适配器范式。
2. **CHANGELOG 根因级记录**：double-EOI、XSDT 截断、FAT prev_cluster、entry_offset 跳 NULL 洞（CHANGELOG.md:8-17,36-37,74）——修复叙事质量高于多数玩具项目，与 Polynoia「注释即缺陷档案」同源。
3. **fs 写新换旧崩溃一致性**（§3.4）与**诚实注释**（SLP_TYP 穷举、caller-beware、AP always idle）是真实工程意识。
4. **但整体是教育演示级**：无测试/CI、CPU 异常 no-op、堆与 PMM 重叠、三个休眠子系统（task_create/UDP/speaker 零调用）、GUI 死代码、版本号三处硬编码、默认运行无盘。**「能跑通演示路径」与「工程可靠」之间差距明显**，这正是教学 OS 的典型形态，不必苛责，但借鉴时必须认清。

---

## 6. 对照 Polynoia：能力映射与路线差异

### 6.1 Polynoia 现状速写（feat/tool-approval-modes，锚点已抽查）

Python 3.12/FastAPI 单体 Runtime（SQLite WAL + SQLAlchemy async）+ React18/Vite Web UI，Tauri/Capacitor 壳复用同一 dist。**agent 计算全部外包宿主已认证 CLI**（PAP/ACP 适配），每 agent 每会话一个 Git worktree（`apps/server/polynoia/sandbox/_core.py:1,269-275`）。工具审批三模式 manual/auto/full_access，`approval_policy.py:1` 开宗明义 **"Conservative tool approval policy, NOT an OS security sandbox"**。Docker 项目运行器 2026-05-31 实现→06-01 回滚（`docs/design/right-rail-roadmap.md:31-35`：太重/环境杂）。OpenRath 事务运行时（`runtime/recorder.py` 等）旁路记账永不 gate 业务。科研 integrity/指标契约/文献 RAG 等见同系列 ErgalicsStudio 文档 §6.1（结论复用，本次抽查 approval_policy/sandbox/right-rail-roadmap/recorder 四处锚点均存在且口径一致）。

### 6.2 能力映射表

| Kil0yOS 能力 | Polynoia 现状 | 判定 |
| --- | --- | --- |
| 长模式/页表/PMM/VMM | Python 进程内存由宿主 OS + CPython 管理 | **无落点** |
| 堆分配器 kmalloc | CPython/pymalloc | **无落点** |
| round-robin 调度/上下文切换 | asyncio + 宿主 OS 调度 | **无落点**（且其本身零消费者） |
| SMP 多核启动 | 宿主 OS 已管多核 | **无落点** |
| FAT32-like fs/ATA 驱动 | 宿主文件系统 + SQLite + worktree | **无落点** |
| ACPI 关机/电源 | 服务器/桌面 OS 已管 | **无落点** |
| Ethernet/ARP/IPv4/ICMP/UDP 栈 | 宿主 TCP/IP + FastAPI/httpx | **无落点**（且无 TCP/DHCP，远弱于宿主） |
| E1000/RTL8139 驱动 | 无硬件交互需求 | **无落点** |
| VGA/GUI/PS/2 | React Web UI + 浏览器事件 | **路线差异** |
| shell/编辑器 | 宿主 CLI + agent 工具 | **已覆盖**（更强） |
| terminal vtable 双端复用 | PAP/ACP 适配器同构 | **已覆盖**（概念同构） |
| bitmap 分配器 | 租约/并发槽位等资源池 | **概念类比**（非代码借鉴） |
| 微内核隔离哲学 | worktree+审批（明确非 OS 沙箱） | **概念参考**（路线已定，见 §6.3） |
| 写新换旧原子发布 | worktree 集成 + Git 原子性 | **已覆盖** |
| CHANGELOG 根因纪律 | ADR + commit 规范 | **已覆盖**（可互鉴） |

### 6.3 路线差异与约束

1. **许可证硬约束**：GPL-2.0 ⊥ Apache-2.0，任何代码不可抄入（含改写片段）；仅思想/概念可参考。
2. **无 OS 级组件需求**：Polynoia 的「隔离」是 Git worktree + 审批策略边界，不是安全边界（approval_policy.py:1,93 明言）；OS 内核机制解决的是硬件抽象与特权级隔离，与「agent 工具调用治理」不在同一问题域。
3. **容器化已否决**：right-rail-roadmap.md 明确回滚 Docker runner——「借 OS 机制强化隔离」的引申路线同样不成立；若未来真要 OS 级沙箱，那是独立架构决策（且应选成熟方案而非玩具内核），与本仓库无关。
4. **用户是 fork 贡献者非所有者**：本文结论未假定可改变上游许可证或路线。

---

## 7. 学习借鉴方案

### 7.1 P0（直接落地）：无

原因：§6.2 映射表几乎全「无落点/已覆盖」；GPL-2.0 代码不可入 Apache-2.0 仓库；Polynoia 无 OS 级组件需求。诚实写「无」，不造项。

### 7.2 P1（产品面增强）：无

原因：shell/GUI/网络命令等产品面均被宿主 CLI、React Web UI、宿主网络栈以更强形态覆盖；GUI 两面板本身是存根，无产品面可借。

### 7.3 P2 / 概念层（仅思想参考，明确标注概念类比、非代码借鉴）

| 概念 | Kil0yOS 证据 | 对 Polynoia 的启示 | 处置 |
| --- | --- | --- | --- |
| 微内核隔离哲学 | 宣称微内核但实为宏内核（§2.2）——恰是**反面教材**：隔离不能靠标签，要靠真实的特权级/地址空间/消息边界 | sandbox 设计若未来升级，「最小特权面 + 显式消息边界」是判据；当前 worktree+审批路线不变 | 概念存档，不落地 |
| bitmap 定长槽位分配 | memory.c:154-290 | 固定容量资源池（租约/并发槽）的位图管理类比；Python 有现成原语，无需自研 | 概念类比，不落地 |
| 写新换旧、成功后释放旧链 | fs.c:816-910 | 与原子发布/worktree 集成同构，可作正确性互鉴 | 已覆盖 |
| 渲染后端 vtable 双端复用 | terminal.c + shell.c:23-26 | 与 PAP/ACP 适配器同构 | 已覆盖 |

### 7.4 跨切面实践（可互鉴的工程纪律，极少）

- **根因级 changelog**：Kil0yOS 的修复叙事（double-EOI/XSDT/FAT）值得对照——Polynoia 已有 ADR 与注释钉 bug 传统，保持即可。
- **版本号单一事实源（反面教材）**：Kil0yOS 三处硬编码版本（main.c:72/shell.c:415,759）随发布漂移风险高；Polynoia 新增任何版本展示应单点派生。
- **诚实注释**：caller-beware / 无 AML 只能穷举 / AP always idle——与 Polynoia「诚实能力标签」同源，保持。

### 7.5 明确不借鉴清单（主体）

| 不借鉴 | 原因 |
| --- | --- |
| boot/GDT/IDT/PIC/长模式切换 | 宿主 OS 与 CPython 之下无此层；GPL 代码不可入 |
| PMM/VMM/堆分配器 | Python 内存由运行时管理；且其双分配器重叠是缺陷而非范式 |
| 调度器/SMP/上下文切换 | asyncio+宿主调度已覆盖；其调度器本身零消费者 |
| FAT32-like fs/ATA/ACPI | 宿主 FS+SQLite 更强；2MiB 盘/8.3 截断/关机穷举 SLP_TYP 均为玩具妥协 |
| 网络栈与 NIC 驱动 | 宿主 TCP/IP 完整（其无 TCP/DHCP）；无硬件交互需求 |
| VGA mode 13h/GUI/PS/2 | React Web UI 路线；GUI 两面板存根、无退出、鼠标无点击 |
| shell/全屏编辑器 | 宿主 CLI + agent 工具更强 |
| lib/string/stdlib | CPython 标准库覆盖 |
| 「微内核」标签本身 | 名实不符（§2.2），不作架构宣称参考 |

### 7.6 落地顺序建议

**不建议落地任何项。** 本仓库对 Polynoia 的价值 = ① OS 学习材料（§8）；② 诚实性审计的对照样本（附录 B：宣称与实现的差距如何逐条核查）；③ 极少数概念类比存档（§7.3）。无代码/机制移植，无排期。

---

## 8. 源码学习路径（作为 OS 学习材料，与 Polynoia 无关，诚实标注）

| 步 | 读什么 | 收获 |
| --- | --- | --- |
| 1 | Makefile + linker.ld + grub.cfg + boot.asm（202 行，逐行） | Multiboot2→长模式全过程：大页恒等映射、PAE/EFER/PG、far jump |
| 2 | gdt.c + idt.c + isr.asm + interrupts.c | 64 位描述符（L=1/D=0）、中断门、GPR 保存/iretq、8259 重映射 |
| 3 | mm/memory.c（493 行，逐行） | bitmap PMM、按需 4 级页表、首适应堆、PANIC；同时看清双分配器重叠缺陷 |
| 4 | scheduler.c + isr.c + pit.c | 合成 iretq 帧、IRQ0 换 rsp 的上下文切换、PIT 时间戳；思考「为何零消费者」 |
| 5 | disk.c + fs/fs.c（重点 :816-910,:1022-1168） | ATA PIO/DMA、FAT 链管理、写新换旧崩溃一致性、目录持久化 |
| 6 | power.c + smp.c + ap_trampoline.asm | ACPI 表解析、>4GiB 临时映射、INIT-SIPI-SIPI、实模式→长模式 trampoline |
| 7 | net/（netif→ethernet→arp→ipv4→icmp→e1000） | 分层协议栈、MMIO 描述符环、中断+轮询双路径；对照 rtl8139 看 PIO 差异 |
| 8 | vga.c + terminal.c + shell.c（GUI 段） | mode 13h 寄存器编程、vtable 双端复用、固定分区桌面；识别存根面板与死代码 |
| 9 | CHANGELOG.md 通读 | 根因级修复叙事；对照源码验证每条宣称（本调研附录 B 即范例） |

---

## 附录 A：关键文件索引

| 主题 | 文件 |
| --- | --- |
| 引导/构建 | `src/boot/boot.asm`、`Makefile`、`linker.ld`、`grub.cfg` |
| CPU/中断 | `src/kernel/core/{gdt,idt,isr,interrupts,main,smp}.c`、`src/kernel/core/{isr,ap_trampoline}.asm` |
| 内存 | `src/kernel/mm/memory.c`、`include/mm/memory.h` |
| 调度/定时 | `src/kernel/sched/scheduler.c`、`src/kernel/timer/pit.c` |
| 文件系统 | `src/kernel/fs/{fs,edit}.c`、`include/fs/fs.h` |
| 驱动 | `src/kernel/drivers/{vga,keyboard,mouse,disk,pci,power,rtc,speaker,device}.c` |
| 网络 | `src/kernel/net/{netif,ethernet,arp,ipv4,icmp,udp,e1000,rtl8139}.c` |
| shell/GUI | `src/kernel/shell/{shell,terminal}.c`、`include/gfx/88front.h`、`include/shell/terminal.h` |
| 治理 | `CHANGELOG.md`、`README.md`、`README.zh.md`、`LICENSE` |

## 附录 B：宣传 vs 实现核查表（诚实性审计）

| 宣称 | 实测 | 判定 |
| --- | --- | --- |
| GitHub 描述（fork）"32-bit" | Makefile:7 `-m64`、elf64、boot.asm 长模式、linker elf64-x86-64；上游描述/README 均 64-bit | **fork 描述陈旧**（v2.0.1 迁移前文案） |
| "microkernel / 微内核" | 全组件单一 ring0 kernel.bin，无用户态/IPC/服务进程 | **名实不符**（宏内核） |
| "4-level page tables" | boot 用三级+2MB 大页（boot.asm:95-133）；VMM 按需建第 4 级 | 部分精确（对 VMM 成立） |
| "PMM bitmap 分配器" | 真实现（memory.c:154-312），但唯一消费者是 VMM，典型运行几乎不用 | 真实现/休眠 |
| "VMM 按需映射" | 真实现（:336-426），唯一调用 power.c:91（>4GiB ACPI） | 真实现/使用面极窄 |
| "heap allocation" | 真，但 main.c:95-96 传 dummy map，mmap 选区逻辑永不生效；与 PMM 重叠无协调 | 真实现/**设计缺陷** |
| "round-robin + 64 位上下文切换" | 机制真（scheduler.c:38-112 + isr.asm:151），**task_create 零调用，从不切换** | **机制真/零消费者** |
| SMP（CHANGELOG 2.3.0） | 真启动（INIT-SIPI-SIPI），AP 恒 hlt，利用率硬编码 0；make run 无 -smp | 真启动/无多处理 |
| "FAT32-like + 持久化" | fs 真实现且 v2.4.1 集中修复；**make run 不挂盘**，持久化需手动 -drive；长名落盘截断 8.3 | 真实现/**交付口径缺口** |
| "ACPI shutdown" | 真，但无 AML，SLP_TYP 7..0 穷举（power.c:211-233，注释自认） | 真实现/诚实妥协 |
| "E1000/RTL8139 网络栈" | 双驱动真实现；RTL8139 未设 poll 回调（默认网卡轮询兜底失效） | 真实现/细节缺口 |
| "DHCP"（README 结构列 dhcp.c） | **src/include 零 dhcp 命中**；IP 硬编码 main.c:134-136；dhcp.c/net.c 不存在 | **不存在/文档陈旧** |
| UDP | API 完整（udp.c）但全仓库零调用，校验和恒 0 | 休眠子系统 |
| "net 命令 wire/chknic/status" | 命令表无 net；实为 ping/ifconfig/netstat（2.4.0 改） | **README 陈旧** |
| "TempleOS-style tiling GUI" | 固定四区布局，非 tiling WM；Files/Edit 面板静态占位文本；CATs 仅 ASCII | **部分存根** |
| "交互式图形 shell" | 真（terminal vtable 共享 execute_command） | 真实现 |
| GUI 可退出 | while(1) 无退出，恢复代码不可达（shell.c:786,864-868）；2.2.0 移除 q | 死代码 |
| "PS/2 keyboard and mouse" | 真；鼠标在 GUI 仅画光标无点击 | 真实现/交互受限 |
| "64-bit interrupt handling" | IRQ 路径真；**isr_handler no-op，CPU 异常静默死循环** | **异常处理缺失** |
| PANIC/ASSERT | 真（memory.c:460-493），仅 VMM OOM 调用 | 真实现/覆盖窄 |
| PC speaker（CHANGELOG 2.3.0） | 驱动真（speaker.c），零调用 | 休眠子系统 |
| 版本治理 SemVer | CHANGELOG 纪律好；版本号三处硬编码、无 tag/CI/测试 | 部分 |

> **审计结论**：Kil0yOS 的**机制实现度高于多数玩具 OS**（长模式/PMM/VMM/FAT/网卡驱动均真代码），但**宣称与交付存在系统性落差**：微内核名实不符、DHCP 缺失、调度器/UDP/speaker 零消费者、GUI 两面板存根、默认运行无盘、CPU 异常 no-op。落差多属「文档滞后 + 演示路径优先」，非恶意造假（CHANGELOG 根因记录与诚实注释可证）。对 Polynoia 而言，本仓库最大的价值恰是这份核查表本身——**「宣称→证据→判定」的审计方法可复用，代码与机制均不可移植（GPL-2.0 ⊥ Apache-2.0，且无问题域落点）**。

---

*本方案基于 commit `a247e8b`（v2.4.1，2026-06-29）源码蒸馏；浅克隆仅含单提交，更早演进史以 CHANGELOG 为准（未独立核实）。Kil0yOS 为教学玩具项目，本文所有「真实现」判定均指机制代码存在且逻辑完整，不代表工程可靠性。Polynoia 对照锚点（approval_policy.py / sandbox/_core.py / right-rail-roadmap.md / runtime/recorder.py）已抽查存在性与口径。*