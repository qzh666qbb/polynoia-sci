# SpecterCore 蒸馏与学习借鉴方案

| 项目 | 内容 |
| --- | --- |
| 调研对象 | [SnowLeopard-io/SpecterCore](https://github.com/SnowLeopard-io/SpecterCore) —— 在浏览器中运行真实 Windows PE 二进制的兼容层（x86/x64 JIT + Win32 HLE + 桌面 UI） |
| 本地检出 | `/tmp/proj-research/repos/SpecterCore` |
| 版本与许可证 | MIT；pnpm monorepo（packages/* + apps/web + scripts），无正式版本号/tag，主干直进 |
| 蒸馏基准 commit | `26e71b5`（2026-09-06，`git log -1` 实测） |
| 调研日期 | 2026-11-16 |
| 蒸馏方法 | 本人对 PE loader/mapper、arch 后端、JIT 管线（decoder/engine/executor/codegen/encoder）、trap-dispatcher、interceptor、handlers、guest-process、SEH、gui-bridge、kernel/contracts、bridges（FS/raster/handle-table/USB）、host 适配器、UI 启动路径、scripts 与 CI 逐文件精读（关键文件全文，长文件读关键段+grep 定位）；行数/测试数/API 计数全部本机实测，不采信 README 自述；README/docs 逐条核查进附录 B |
| 对照基准 | Polynoia 本仓库 `feat/tool-approval-modes` 分支（Python 3.12 FastAPI + React 18；计算外包宿主 CLI，非浏览器计算） |
| 路径约定 | SpecterCore 锚点均相对其仓库根（如 `packages/core/src/pe/mapper.ts:144`）；Polynoia 锚点相对本仓库根。所有 `文件:行号` 均为本人实际读过的行 |

---

## 0. TL;DR

SpecterCore 是一个**技术上真实、工程上诚实、但对 Polynoia 直接借鉴价值偏低**的项目。它真的能在浏览器里把微软原版 notepad.exe（x86 与 x64）跑到「打开对话框→选文件→编辑→保存对话框→写回」的完整链路，把 XP 原版 winmine.exe 跑起来；其核心是一套 Wine 式高层仿真（HLE）：不仿硬件，在 Win32 API 边界用 TypeScript 实现契约，用 IAT trap-stub 把每一次 API 调用劫持回 JS。

对 Polynoia 的意义主要是**架构印证与范式借鉴**，不是代码搬运：

1. **「边界拦截 + 契约桥接」与 Polynoia 的 MCP 工具拦截 + 审批同构**——SpecterCore 在 Win32 API 边界拦截，Polynoia 在宿主 CLI 工具调用边界拦截；两者的 interceptor→handler→bridge 三段式可作为 Polynoia 工具网关分层的参照系。
2. **contracts-first + DI + 类型化事件总线 + 拓扑装配**（kernel 723 行做到了教科书级小而全），可对照 Polynoia 的 events/recorder 体系查漏。
3. **确定性护栏与诚实降级**：maxSteps 步数上限、编译失败→fault block、`ERROR_NOT_IMPLEMENTED` 显式返回、`cleanExit` 只认 ExitProcess——这套「宁可确定性失败也不静默错」的语义与 Polynoia fail-closed 审批精神一致，可提炼为 runtime 侧惯例。

反面同样重要：**cmd.exe「真交互」依赖二进制补丁废掉 `__security_check_cookie`**（附录 B 第 1 条），README 的 API 数（~250）与实测（547）、像素格式（BGRA vs 实为 ARGB）等多处口径漂移；x86 JIT/PE 本体、浏览器内计算、真实 Windows 二进制再分发，对 Polynoia 全部是「明确不借鉴」。P0 只有 1 项轻量借鉴，重心在不借鉴清单（§7.5）与架构印证（§6）。

---

## 1. 项目概览

### 1.1 定位：浏览器里的 Wine，不是模拟器

SpecterCore 的自我定位（README 首段）是「browser-based Windows compatibility layer」。它与 QEMU/Bochs 式全系统模拟的本质区别：**不仿真 CPU 之外的任何硬件**，磁盘/图形/输入全部由 JS 桥接实现 Win32 契约（Wine 路线）；与 v86/JSLinux 式「跑一个 OS 镜像」的区别：**直接加载单个 PE 文件**，没有内核态、没有 NT 系统调用层，Win32 DLL 导入表就是全部的系统边界。

一句话概括技术路径：PE 解析→节映射进 WASM 线性内存→IAT 每个槽位改写为 trap 桩→x86/x64 机器码按基本块 JIT 成 WASM→执行到 `int 0x2E` 陷阱→JS 侧按 `模块!函数` 分发到 handler→handler 调 bridges 完成真实语义（OPFS 文件、Canvas 光栅化、宿主文件对话框）。

### 1.2 规模实测（不抄 README）

以 `find + wc -l` 实测（基准 commit `26e71b5`，仅 `.ts/.tsx` 源文件）：

| 包 | 行数（含测试） | 职责 |
| --- | --- | --- |
| packages/core | 17,742 | PE/JIT/API/process 全部核心 |
| packages/ui | 7,541 | React 桌面、窗口管理、guest 启动 |
| packages/bridges | 2,927 | FS/GDI 光栅/USB 桥 |
| packages/shared | 1,804 | 遗留 shell 解释器、installer、pattern |
| packages/contracts | 1,764 | DI token、事件表、接口契约 |
| packages/host | 1,678 | OPFS/WebGPU/WorkerPool/Audio 宿主适配 |
| packages/kernel | 723 | DI 容器 + 事件总线 + 插件拓扑 |
| packages/drivers | 347 | USB PnP/IRP 薄驱动层 |
| apps/web | 182 | Vite 入口壳 |
| **packages+apps 合计** | **30,446** | |
| scripts | 10,804 | run-exe CLI、基准、样例构建、argcount 检查等 |

测试实测：**31 个测试文件、260 个 `it/test` 用例**（kernel 30 / shared 41 / host 23 / bridges 77 / core 74 / drivers 7 / ui 8），vitest node 环境。核心包 core 一万七千行只有 74 个用例，其中含全链路集成测试（`sample-integration.test.ts` 断言 hello.exe exit code 7 + stub 调用顺序）；**JIT codegen/decoder 的指令级覆盖依赖集成测试间接兜底**，这是测试结构的真实短板。

### 1.3 技术栈

| 层 | 选型 | 备注 |
| --- | --- | --- |
| 语言 | TypeScript（strict），全 monorepo 无第二语言 | JIT 输出的 WASM 由手写编码器生成，非 Rust/C 编译 |
| JIT 目标 | WASM MVP 子集，`env.memory` 导入共享线性内存 | `wasm-encoder.ts` 手写 uleb/sleb32/sleb64（589 行） |
| 构建 | pnpm workspace + Vite + tsc | CI Node 24（typecheck/lint/test/build），deploy Node 22（仅 build） |
| UI | React 18 + 自绘窗口系统 | 非组件库桌面框架 |
| 存储 | OPFS（每实例独立目录）+ MemoryFileStore 可换 | `host/src/opfs.ts` |
| 图形 | 纯软件光栅化（Uint32Array）→ Canvas | WebGpuAdapter 仅初始化，渲染标注 P3 |
| 测试 | vitest（node env） | 无浏览器端 e2e |
| 治理 | 无 release/tag/CHANGELOG，里程碑制（README P1/P2/P3 标注） | 详见 §1.4 |

### 1.4 版本治理：里程碑制，无正式治理

无 tag、无版本号、无 CHANGELOG、无 CONTRIBUTING。演进痕迹靠三处：README 的 P1（已达成）/P2/P3 标注、代码内 `TODO(P3)` 注释、以及 decoder 注释引用的 `progress.md session 16`——**该 progress.md 不在仓库中**，缺陷档案的外部引用已断链（本身即一处诚实性瑕疵）。CI（`.github/workflows/ci.yml`）跑 typecheck/lint/test/build 四关；`scripts/bench.ts` 注释宣称「CI 下降 >5% 应阻断」但 ci.yml 并不跑 bench（附录 B）。结论：这是一个**单人/小团队高速迭代的研究性工程**，治理成熟度低，但代码内注释纪律异常好（见 §5）。

---

## 2. 架构总览

```mermaid
flowchart TB
    subgraph UI["packages/ui (React 桌面)"]
        DC["desktop-controller.tsx<br/>launchGuestWindow / launchGuestConsole"]
        BW["builtin-win.ts<br/>真实 Windows 二进制 provisioning"]
    end
    subgraph KERNEL["packages/kernel + contracts"]
        DI["container.ts (Symbol token DI)"]
        EB["event-bus.ts (类型化事件)"]
        PR["plugin-registry.ts (三态 DFS 拓扑)"]
    end
    subgraph CORE["packages/core"]
        PE["pe/loader.ts + mapper.ts<br/>解析/映射/IAT 重写"]
        ARCH["arch/x86.ts / x64.ts<br/>ArchBackend 策略"]
        JIT["jit/ decoder→IR→codegen→<br/>wasm-encoder→engine→executor"]
        TRAP["jit/trap-dispatcher.ts<br/>int 0x2E → EAX=index"]
        INT["api/interceptor.ts<br/>api-set 归一化 + 分发"]
        H["api/handlers-*.ts + process/startup-handlers.ts<br/>≈350+ API handler"]
        GP["process/guest-process.ts<br/>GuestProcessRunner 终态语义"]
        SEH["process/seh.ts (x86 两阶段)"]
        GUI["process/gui-bridge.ts<br/>嵌套 WndProc executor"]
    end
    subgraph BR["packages/bridges + host"]
        FS["fs.ts + handle-table.ts<br/>句柄/共享模式/WinError"]
        RAS["raster.ts GdiSurface<br/>ROP3 全 256 真值表"]
        HOST["opfs.ts / gpu.ts / audio.ts<br/>worker-pool.ts"]
    end
    DC --> GP
    BW --> DC
    GP --> PE --> JIT
    ARCH --> PE
    ARCH --> TRAP
    JIT --> TRAP --> INT --> H
    H --> FS --> HOST
    H --> RAS
    H --> GUI --> JIT
    GP --> SEH
    KERNEL -.DI/事件/装配.-> CORE
    KERNEL -.-> BR
```

贯穿性设计原则（源码可证的三条）：

1. **单一地址空间**：整台「客户机」就是一块 WASM 线性内存。CPU 上下文（寄存器/EFLAGS/TSC）也放在这块内存的固定偏移（`CTX_BASE=0x1000`，`jit/cpu.ts`），JIT 出的 WASM 与 JS handler 读写同一块内存，**没有跨边界拷贝**。
2. **边界即契约**：guest 与宿主之间只存在两种通道——IAT trap（guest 主动调 API）与 WndProc 回调（宿主主动调 guest）。两条通道都由 ArchBackend 统一 marshalling，其余一切（文件/图形/对话框）都在 JS 侧闭环。
3. **可替换适配器**：FileStore、GdiBridge、FileDialogProvider、UsbHostAdapter 全部经 DI token 注入，存在 Null/Memory 实现兜底（`bridges/src/graphics.ts` 的 NullGdiBridge 全 NOT_IMPLEMENTED），headless CLI（`scripts/run-exe.ts`）与浏览器 UI 复用同一 core。

---

## 3. 核心技术蒸馏

### 3.1 PE 加载与映射：双架构、防 JS 数值陷阱

`pe/loader.ts`（317 行，全读）同时支持 PE32 与 PE32+：magic 分支（:62-65）、ImageBase 按 8/4 字节读（:69）、`rvaToOffset` 跳过 `rawSize==0` 的节（:92-105，注释指明 .bss/.tls 曾因此错位）、重定位支持 HIGHLOW 与 DIR64（:238-259）。两处值得学的细节：

- **x64 ordinal 判定用值比较而非位运算**（:221-223）：注释解释 JS 位运算会把数截断成 int32，`IMAGE_ORDINAL_FLAG64`（bit63）位与运算恒假——这是 JS 做二进制解析的经典陷阱，作者用 `value > 0x8000000000000000` 式比较绕开。
- **TLS 模板 cap 0x100000**（:272）：对畸形 TLS 目录做上限防御，不信任输入。

`pe/mapper.ts`（158 行，全读）把节铺进线性内存并做重定位：DIR64 用 `low + high * 4294967296` 合成 64 位值（:95-101，避开 BigInt 热路径）；PE32+ 首选基址高于 `MAX_IMAGE_BASE=0xf0000000`（:27）时强制重定位到 `X64_BASE=0x01000000`（:24），保证 guest 指针始终落在 32 位可表达范围内——这是「guest 地址 <4GB」这一全局不变量的源头。IAT 槽位写入用 `fn.index` 而非循环变量（:144-148，注释指明跳过项曾导致索引错位）。

> **借鉴判定**：PE 本体对 Polynoia 无落点（不解析二进制）。但「JS 数值截断陷阱的防御式写法 + 输入 cap」属于通用二进制/协议解析纪律，若 Polynoia 未来做产物指纹或归档解析可参考；当前仅记录，不立项。

### 3.2 IAT trap-stub：HLE 的劫持机制（全项目最核心 20 行）

mapper 把每个导入函数的 IAT 槽指向 `STUB_BASE=0x00200000`（mapper.ts:17）起的桩区，桩由 `arch/x86.ts` 的 `emitImportStub`（:33-54）发射：

```text
B8 <idx32>     mov eax, stub_index    ; 5 字节
CD 2E          int 0x2E               ; 2 字节陷阱
C2 <N16>       ret N                  ; stdcall callee 清栈，N=argCount*4
```

argCount==0 时发 plain `C3 ret`（8 字节桩）。x64 侧（`arch/x64.ts:26-42`）**恒 plain ret**——x64 调用约定 caller 清栈，桩不能动栈。guest 代码 `call [IAT]` 后陷阱触发，`jit/trap-dispatcher.ts`（51 行，全读）捕获向量 `0x2E`，从 EAX 取 stub index，`arch.marshalTrapArgs` 读参数（x86 从 `[esp+4+i*4]`；x64 从 rcx/rdx/r8/r9 + `[rsp+0x28+(i-4)*8]`，x64.ts:98-112），交给 interceptor，返回值经 `arch.writeTrapReturn` 写回 eax/rax。

**桩的 ret N 依赖精确的 stdcall 参数字节数**，这就是 `X86_API_ARG_COUNT` 表存在的全部理由：数错→callee 清栈错→caller 栈漂移→后续 ret 弹垃圾→假 exit。表实测 **547 条**（`pe/api-arg-counts.ts`，766 行；README 称 ~250，见附录 B），cdecl 的 CRT 函数恒 0，模块限定 ordinal 键如 `'wldp.dll!#10': 3` 优先于裸名（x86.ts:25-31）。x86 marshal 固定读满 8 个参数槽而非按 argCount 截断（x86.ts:100-109），注释说明零值参数对 handler 有意义。

> **借鉴判定**：机制本身不可移植，但**「拦截点写入确定性小桩 + 中央 dispatcher 按索引分发 + 参数 marshalling 与架构解耦」**与 Polynoia MCP 工具拦截层同构：宿主 CLI 的工具调用即「trap」，approval/interceptor 即「dispatcher」。可作为 §6.2 的架构印证，不产生代码借鉴。

### 3.3 x86/x64 → WASM 基本块 JIT

管线：`x86-decoder.ts`（1237 行）→ IR → 12 个 `codegen-*.ts` 分文件 lower → `codegen.ts`（459 行，全读）总分派 → `wasm-encoder.ts` 手写 LEB128 编码 → `engine.ts`（135 行，全读）编译缓存 → `executor.ts`（104 行，全读）块循环。

关键机制（全部实读）：

| 机制 | 锚点 | 内容 |
| --- | --- | --- |
| 按块缓存 | engine.ts:44-48 | 以 startAddress 为 key 缓存已编译 WASM 模块 |
| 不支持指令→确定性 fault | engine.ts:59-65, :104-114 | UnsupportedError 编译成 faultBlock，执行即返 STATUS_FAULT，**不是抛异常崩掉** |
| 验证失败 dump | engine.ts:124-130 | WASM 编译验证失败时 dump 模块 hex，可离线复盘 |
| 步数护栏 | executor.ts:39 | `DEFAULT_MAX_STEPS=50_000_000`，超限进 limit 终态（:100） |
| 退出启发式 | executor.ts:62 | `eip==0` 或 `0xCCCCCCCC`（未初始化栈填充）视为退出 |
| 双 try 兜底 | executor.ts:71-83 | compile 与 entry 调用分别 try，任一失败→fault |
| 块截断续编译 | x86-decoder.ts | 'unexpected end of block' 时按直线块截断，剩余下块再编 |
| 零指令防死循环 | x86-decoder.ts | 零指令块抛 UnsupportedError，防同一 EIP 反复编译 |
| 串指令 | codegen-string.ts:1-35 | REP/REPE/REPNE + DF 方向标志感知步进 |
| FPU 现状 | codegen.ts:264-267 | fldcw/finit no-op、fstcw 恒 0x037F；grep 证实 decoder 无 fadd/fmul——**FPU 算术未实现**，够跑 notepad/winmine 不够跑浮点应用 |

内存布局（`jit/cpu.ts` 202 行全读 + `jit/runtime.ts` 126 行全读）：初始 512 页线性内存；CTX_BASE=0x1000 放 16×64 位寄存器槽 + RIP@128 + EFLAGS@132 + INT_VECTOR@136 + TSC@140（CTX_SIZE=148），XMM 在 +0x100、FPU 在 +0x200；默认映像基址 0x400000，栈顶 0x08000000 留 512KiB headroom。runtime 每次访问新建 DataView（:49-52 注释：memory.grow 会使旧 view 失效），`readInt32` 经 ensure() 允许读操作触发内存增长（:110-113），getReg（Int32）与 getReg64（BigInt）分离避免热路径 BigInt 开销。

> **借鉴判定**：JIT 本体对 Polynoia 零落点（计算在宿主 CLI，不在浏览器，不自研数值内核）。但三条工程语义值得提炼：**(a) 不支持的操作编译成确定性 fault 而非崩溃；(b) 硬性步数上限作为失控护栏；(c) 失败时自动 dump 可复盘产物**。与 Polynoia `runtime/budget.py`、`runtime/effects.py` 的护栏方向一致，见 §7 P1。

### 3.4 ArchBackend：把架构差异收敛为策略对象

`arch/x86.ts`（146 行）与 `arch/x64.ts`（152 行）各实现同一接口，差异点全部收进策略：指针宽度、stub 发射（ret N vs ret）、参数 marshalling、WndProc 回调帧构造（x86 20 字节帧 :80-98；x64 `frameR=(rsp&~0xf)-0x40` 保证 call 时刻 rsp%16==8，外加 8 字节哨兵 :84-96）、OPENFILENAME/WNDCLASSEXW 结构体偏移、`supportsSeh` 布尔（x64.ts:22 为 false）。上层 guest-process/gui-bridge/file-dialogs 完全不写 `if (is64)`，只调 arch 接口。x64 `writePointer` 高 4 字节清零（guest 地址 <4GB 不变量的执行端）。

瑕疵：x86.ts 头注释仍称 argcount 表在 mapper.ts（实际已迁至 api-arg-counts.ts），注释漂移一处。

> **借鉴判定**：策略模式收敛平台差异是通用范式。Polynoia 的四个宿主适配器（`adapters/{claude_code,codex,opencode,acp}.py`）面临同构问题（协议/审批语义/流式格式差异），SpecterCore 证明了「差异全部下沉策略对象、编排层零分支」可以做到多干净——**印证现有 adapters 分层方向正确**，可对照检查是否有架构分支泄漏进编排层。

### 3.5 API 拦截与分发：api-set 归一化 + 诚实降级

`api/interceptor.ts`（96 行，全读）：key 统一小写 `module!proc`；`normalizeApiSetModule`（:18-31）把 `api-ms-win-*` 归一到真实 DLL，`core-com-*→ole32` 特例先行（注释解释）；**未挂钩 API 不抛异常**：发 `core:api:not-implemented` 事件、returnValue=0、SetLastError(ERROR_NOT_IMPLEMENTED)（:69-71），guest 得到与真 Windows 一致的「函数存在但没实现」语义，可自行走降级分支。per-pid lastErrors 隔离多进程。

handler 规模实测：`handlers-kernel32.ts`（754 行）80 键、`handlers-user32.ts`（116 行）13 键、ucrt 29 键、msvcrt 4 键、gdi32 1 键（GetDeviceCaps→32bpp），加 `startup-handlers.ts`（2192 行）136 个 hook 与 232 个独立 `.hook()` 调用，**合计 ≈350+ 个 API handler**。`handlers-user32.ts:15-24` MessageBoxW 恒返 IDOK 不弹框（TODO(P3) 明示）；msvcrt rand/srand 注释（handlers.ts:31-34）写明是为 winmine 雷区随机数服务。

> **借鉴判定**：**ERROR_NOT_IMPLEMENTED 式诚实降级**是最值得学的一条：拦截层对未覆盖能力返回协议内的显式「未实现」错误码 + 发事件，而不是静默吞掉或假装成功。Polynoia 工具审批拒绝已是 fail-closed，但对「适配器不支持某宿主能力」的场景可对照检查是否同样返回结构化 not-implemented 而非裸异常。列 P1 候选。

### 3.6 参数计数表 = 注释即缺陷档案

`api-arg-counts.ts` 的 547 条不是抄 SDK 头文件，而是**逐条带着崩溃现场的考证注释**：getcpinfo 条目上方 :186-192 记录 DBCS 代码页链上数错参数导致 notepad 0x1b5 处崩溃的全过程（README 引用此注释属实）；GROUP2 移位表 sar→shl 的 bug 档案在 x86-decoder.ts（曾坏 notepad wcslen @0x40cbe6，引 progress.md session 16——文件已不在仓库）；brandingformatstring/getnativesysteminfo/rtlcreateunicodestringfromasciiz/netwkstagetinfo 等条目各带一段「为什么是这个数」的推理。配套工具 `scripts/check-argcounts.ts` 扫 notepad 导入表找缺 argCount 的函数。

> **借鉴判定**：「**注释即缺陷档案**」——把崩溃地址、错误假设、修正依据写进数据条目旁，使一张查找表变成可审计的知识库。这与 Polynoia「注释/台账记录决策依据」的文化同向；OpenRath 台账（`runtime/recorder.py`）记运行事实，SpecterCore 注释记考证依据，两者互补。作为工程惯例吸收，不立项。

### 3.7 GuestProcessRunner：终态语义与运行时探针

`process/guest-process.ts`（485 行，全读）是 headless 与 UI 共用的进程编排器：

- **cleanExit 语义**（:100-106 注释）：只有 guest 显式调 ExitProcess 才算干净退出；maxSteps 超限、fault、eip 启发式退出都标记为非干净——「跑完了」与「跑对了」分离。
- **patches**（:200-208）：裸内存补丁选项，注释直言为 cmd 的 GS cookie 服务（UI 侧实际用法见附录 B 第 1 条）。
- **probes**（:209-217）：按 eip 命中的运行时探针，注释记录 cmd 格式化器 0x42e327/0x4317b4 两个断点的用途。
- **interactive**（:160-166）：GetMessageW 无消息时阻塞等宿主回调，而非空转烧 maxSteps。
- dispatcher 预留 16 参数槽（:403-405，CreateWindowExW 12 参）；SEH 哨兵向量分支 + ExitProcess 检测（:414-428）；结果组装带终态/stub 轨迹（:445-458）。
- MUI 卫星资源合并（startup-handlers.ts:2014-2055）：按 en-US/zh-CN/zh-Hans 搜索路径合并 .mui 资源节，notepad 中文版菜单由此而来。
- Inno Setup 安装器支持：RT_RCDATA/overlay 完整性（startup-handlers.ts:82-88）、computeOverlayStart（guest-process.ts:36-52）、TLS inline 回调（:1333-1343）、GetProcAddress 动态桩 allocDynamicStub（:649，模块限定 ordinal 查找 :658）、ResolveDelayLoadedAPI（:699-740，x64 8 字节 thunk + bit63 ordinal）。

> **借鉴判定**：**cleanExit 三分终态（成功/受限/故障）+ 终态附带执行轨迹**的语义直接可映射到 Polynoia 宿主 CLI 会话结果：区分「agent 正常完成」「预算截停」「协议故障」，且截停不算成功。对照 `runtime/budget.py` 与 adapters 的结果组装，列 P1 候选。patches/probes 这类二进制 hack 不借鉴。

### 3.8 SEH 与嵌套执行：宿主回调 guest 的完整闭环

`process/seh.ts`（650 行，读头 120 行+关键段）：x86 两阶段 search/unwind 协议，SEH_SENTINEL_VECTOR=0x2d（:23）作为「异常已移交 guest handler」的哨兵，EXCEPTION_TRANSFERRED=-2；snapshotRegs/restoreRegs 经 getReg64/setReg64（:41-56）；fs:[0] 映射到 guest 地址 0 的注释（:88-110）；**x64 SEH 明确写 out of scope**（:89-92，需 .pdata 表展开，未做）——诚实标注能力边界而非假装支持。

`process/gui-bridge.ts`（1603 行，读 :1290-1430）：DispatchMessageW 把消息记录转成对 guest WndProc 的**嵌套 Executor 调用**（maxSteps 500_000，:1382-1386），独立于主循环的步数预算；系统类 EDIT 的 WM_PAINT 直接 flush 不进 guest。瑕疵：`console.log('[GDI-walk]…')` 调试日志留存在生产路径。

`process/file-dialogs.ts`（193 行，全读）：comdlg32 GetOpenFileName/GetSaveFileName 四变体 hook（:183-186），转宿主 fileDialog provider；无 provider 时返回 0（取消）而非崩溃（:118-121）；选中后**按 arch 偏移写回 OPENFILENAME 的 lpstrFile/nFileOffset/nFileExtension**（:141-156），双 NUL filter 块解析；CommDlgExtendedError→ERROR_CANCELLED（:189-192）。这条链是 README「notepad 打开/保存对话框」宣称的真实支撑。

> **借鉴判定**：嵌套执行独立预算（主循环 50M vs 回调 500K）是「**子调用不共享父预算、单独限额**」的好示范，可对照 Polynoia 工具内嵌套调用的预算归属。x64 SEH 的「明确 out of scope 注释」是诚实口径的又一例。SEH 本体不借鉴。

### 3.9 kernel + contracts：723 行的教科书级微内核

四文件全读：`container.ts`（92 行）Symbol token DI，register 重复抛错、registerInstance 显式覆盖（last-wins 语义在 docs/ARCHITECTURE.md 扩展指南表明示）；`event-bus.ts`（58 行）类型化事件（contracts/events.ts 的 KernelEvents 全表约束 payload 类型），监听器异常逐个隔离、快照迭代防注册期变更；`plugin-registry.ts`（70 行）**三态 DFS 拓扑排序，检测到环时报出完整环路径**；`kernel.ts`（128 行）setup/start/stop 生命周期，stop 按依赖逆序、逐插件 catch 不中断整体。`contracts/tokens.ts` 22 个 token，`contracts/di.ts` Token=Symbol+类型 brand。

一处 quirk：kernel stop 流程先 `events.clear()` 再 emit('kernel:stop')，该事件实际零监听器（实读确认）——生命周期收尾事件形同虚设，属实现瑕疵而非设计。

> **借鉴判定**：Polynoia 是 Python 单体，不需要 TS 式 DI 容器；但**类型化事件表（事件名→payload schema 集中声明）+ 监听器异常隔离 + 依赖环显式报错**三件事可对照 `runtime/events.py` 查漏：事件 payload 是否有集中契约、单个 observer 抛错是否会污染主流程（OpenRath `_isolated` 已做隔离，`recorder.py:41`）、装配环是否有可诊断报错。列 P1 对照项。

### 3.10 bridges：FS 契约与软件光栅

`bridges/fs.ts`（478 行，全读）：CreateFile 五 disposition + 共享模式冲突（handle-table.ts 77 行，byPath 索引）、搜索句柄游标（FindFirst/Next）、**错误一律转 WinError 码返回而不抛 JS 异常**——guest 看到的是 GetLastError 语义。两处诚实简化：mapError 用正则匹配 JS 错误消息字符串（:59-67，脆弱，宿主文案变更即失效）；lockFile 忽略字节范围（:447-459）。readFile 每次开闭 store 文件，无缓存。

`bridges/raster.ts`（435 行，全读）：GdiSurface 为 **0xAARRGGBB** Uint32Array（README 称 BGRA，不符，附录 B）；`applyRopPixels`（:69-83）对 ROP3 做 32 位逐位真值表求值——**全 256 个 ROP3 索引数学完备**，不是挑几个常用的实现；ROP2 16 项映射表（:37-54）；Bresenham 线、扫描线多边形填充、blit 缩放（pattern 固定白，:409-414 诚实简化）、逐像素裁剪。`graphics.ts`（669 行）NullGdiBridge 全 NOT_IMPLEMENTED 占位与 CanvasGdiBridge 可换。`usb.ts`（93 行）句柄→UsbHostAdapter 直通，drivers 层（347 行）只做 IRP 转发/PnP 匹配——USB 是架构占位，无真实设备语义。

host 侧：`opfs.ts` 每实例独立目录=隔离虚拟盘；`gpu.ts` WebGpuAdapter 仅初始化（渲染 P3）；`worker-pool.ts` max32 已注册但 **guest 实际在主线程执行**（未接线）；`audio.ts` AudioWorklet 混音环缓冲 8192。另 `core/process/memory-manager.ts`（153 行）是独立稀疏页图+bump 堆，注释「future WASM JIT can install」——**不是实际 guest 内存路径**，读代码时勿混淆。

> **借鉴判定**：「错误转协议错误码而非跨边界抛异常」与 §3.5 诚实降级同源，是桥接层通用纪律。ROP 真值表、光栅化、OPFS、USB 对 Polynoia 全部无落点。FS 桥的「正则匹配错误消息」是反面教材：Polynoia adapters 若靠字符串匹配宿主 CLI 输出判错，同样脆弱，应优先结构化信号。

---

## 4. 功能蒸馏：真实现 / 半真 / 演示级

| 功能 | 等级 | 证据 |
| --- | --- | --- |
| notepad x86 全链（含打开/保存对话框、MUI 中文资源） | **真实现** | file-dialogs.ts 写回 OPENFILENAME；startup-handlers MUI 合并；二进制 307,712B 实测 i386 |
| notepad x64 全链 | **真实现** | notepad-x64.exe 360,448B；x64 ArchBackend + DIR64 重定位 + 对话框结构体 x64 偏移 |
| winmine（XP 原版扫雷） | **真实现** | 119,808B 与 XP 原版一致；msvcrt rand/srand 专为其挂钩 |
| cmd.exe x86 交互 | **半真** | 依赖 patches 废 `__security_check_cookie`（desktop-controller.tsx:740-746）+ 空命令行 hack（:732-736），详见附录 B 第 1 条 |
| cmd.exe x64 | bring-up 中 | README 自认剩余 x64 栈/地址布局缺口；probes 注释记录断点 |
| SEH（x86） | 真实现 | seh.ts 两阶段协议 + 集成路径 |
| SEH（x64） | 明确未做 | seh.ts:89-92 out of scope 注释 |
| Inno Setup 安装器 | 真实现 | overlay/TLS/RT_RCDATA 全链（startup-handlers.ts） |
| MessageBox 弹框 | **演示级** | handlers-user32.ts:15-24 恒返 IDOK，TODO(P3) |
| FPU 浮点算术 | 未实现 | decoder 无 fadd/fmul；fldcw no-op |
| GPU 渲染 | 占位 | gpu.ts 仅初始化；实际 Canvas 软件光栅 |
| 多核/Worker 执行 | 占位 | worker-pool 注册但 guest 主线程跑 |
| USB 设备 | 架构占位 | 直通 adapter，无真实设备语义 |
| JS 原生桌面应用（FileExplorer/Photos/Browser 等） | 真实现（非 guest） | apps.tsx：与真 guest 应用并列，勿混为「Windows 兼容」能力 |
| 遗留 JS shell 解释器 | 遗留演示级 | shared/shell/interpreter.ts 横幅伪装 Windows 10.0.22621；已被真 cmd 替换（apps.tsx 注释） |
| headless CLI（run-exe） | 真实现 | scripts/run-exe.ts 214 行：diagnose() 故障点反汇编；args 未 marshalling 标注 P2 |
| .bkapp 安装器 | 真实现（JS 应用生态） | shared/installer.ts：JSON 清单 + registry.json |

---

## 5. 设计哲学（源码可证的四条）

1. **契约边界优先于硬件仿真**：整个项目没有一行外设仿真代码；所有「像 Windows」的部分都是 API 契约的 JS 实现。这让 30K 行做到 Wine 数百万行才有的部分能力——代价是每个 API 都要手工考证（547 条 argcount 注释即成本凭证）。
2. **确定性失败优于静默错误**：UnsupportedError→faultBlock、maxSteps 终态、cleanExit 只认 ExitProcess、未挂钩 API 返 ERROR_NOT_IMPLEMENTED——四种机制同一精神：**失败要可归因、可复现、可被上层区分**。
3. **注释即缺陷档案**：数据表条目、decoder 移位表、arch 头注释里写满崩溃地址与考证推理（§3.6）。代码是自解释的，但「为什么是这个魔数」被刻意保留——这是单人项目对抗遗忘的生存策略，也是审计者最好的材料。
4. **诚实标注能力边界**：x64 SEH out of scope、MessageBox TODO(P3)、GPU P3、run-exe args P2、blit pattern 固定白——未做的地方几乎都有明示。**但诚实纪律在 README 层失守**（cmd 补丁不提、API 数滞后、像素格式写错），代码比文档诚实，这是附录 B 的总基调。

---

## 6. 对照 Polynoia

### 6.1 可复用模板基线（沿用已核实结论，锚点本次自查存在）

本节沿用《ErgalicsStudio蒸馏与学习借鉴方案》§6.1 对 Polynoia 的基线结论，关键锚点本次已重新核实存在：`apps/server/polynoia/mcp/approval_policy.py`（:48 SHA256 参数绑定）、`mcp/approval.py`、`runtime/recorder.py`（:41 `_isolated` 旁路包装）、`research/metric_contract.py`、`benchmark/provenance.py`、`docs/design/right-rail-roadmap.md`（:31-35 Docker 2026-05-31 实现→06-01 回滚）、`docs/design/tool-approval-modes-2026-11-13.md`、`adapters/{acp,claude_code,codex,opencode,pool}.py`、`skills.py`、`tool_policy.py`、`runtime/{budget,effects,events,inspector,leases,checkpoints}.py`、`installers/`、`sandbox/`、builtin_skills 22 技能。

Polynoia 硬约束（对照的前提，不可被借鉴项推翻）：计算外包宿主 CLI（Claude Code/Codex/OpenCode，PAP/ACP 协议），每 agent 每会话 git worktree；**计算在宿主不在浏览器**；Docker 已否决；不自研数值内核；审批已强（fail-closed + SHA256 参数绑定），**不借鉴任何更弱的审批语义**；OpenRath 台账旁路永不 gate 业务；Apache 2.0（MIT 代码可带署名提取，但本方案无代码提取项）。

### 6.2 能力映射表

| SpecterCore 能力/范式 | Polynoia 现状 | 判定 |
| --- | --- | --- |
| 边界拦截三段式（trap→interceptor→handler→bridge） | MCP 工具拦截 + approval + adapters 已同构 | **已覆盖**（架构印证） |
| 审批/授权语义 | fail-closed + SHA256 参数绑定，强于 SpecterCore（后者无授权概念） | **已覆盖且更强，不借鉴** |
| contracts-first 类型化事件表 | runtime/events.py 存在；payload 集中契约化程度待对照 | **部分**（P1 对照项） |
| 监听器异常隔离 | recorder `_isolated` 已做（旁路）；主事件总线待对照 | **部分** |
| 依赖拓扑装配 + 环诊断 | Python 单体显式装配，无插件图 | **路线差异**（不引入 DI 容器） |
| maxSteps 硬护栏 + limit 终态 | runtime/budget.py 已有预算机制 | **部分**（终态三分语义可对照） |
| cleanExit 三分终态 + 执行轨迹 | adapters 结果组装存在；「截停≠成功」语义待对照 | **部分**（P1） |
| ERROR_NOT_IMPLEMENTED 诚实降级 + 事件 | 审批拒绝结构化；「宿主能力缺失」路径待对照 | **部分**（P1） |
| 确定性 fault + 失败 dump 产物 | runtime/checkpoints.py、inspector.py 有复盘设施 | **部分**（对照 dump 触发面） |
| ArchBackend 策略收敛架构差异 | 四适配器分层已存在 | **已覆盖**（对照分支泄漏） |
| 注释即缺陷档案 | OpenRath 记运行事实；考证型注释无制度化 | **空白但属惯例**（不立项） |
| x86/x64 JIT、PE 加载、SEH、ROP 光栅、OPFS | 无对应需求 | **路线差异，不借鉴** |
| 浏览器内计算、真实 Windows 二进制分发 | 计算在宿主 CLI；二进制再分发有许可风险 | **后置/否决** |
| patches/probes 二进制 hack | 无对应物 | **不借鉴** |
| WorkerPool/GPU/USB 占位 | 无对应物 | **不借鉴** |

### 6.3 路线差异的本质

SpecterCore 把「不可信计算」拉进浏览器沙箱自己执行，因此需要自建 CPU/内存/API 全套；Polynoia 把「不可信计算」推给宿主 CLI 进程，自己只做**编排、拦截、审批、台账**。两者是同一问题（安全地驱动外部智能体执行）的两个相反解。因此 SpecterCore 的「重实现」部分（JIT/PE/光栅，占其代码量 70%+）对 Polynoia 全部无落点；有落点的只有「边界治理」部分（interceptor/kernel/终态语义/诚实降级），而这部分 Polynoia 多数已覆盖且审批更强。**本方案借鉴总价值：低。这是诚实结论，不是调研不足。**

---

## 7. 借鉴方案

### 7.1 P0（立即，1 项）

**P0-1：宿主会话终态三分语义对照与补齐（cleanExit 范式）**

- **借鉴什么**：guest-process.ts:100-106 的 cleanExit 语义——只有被编排方显式声明完成（ExitProcess）才算成功；预算截停（maxSteps）、确定性故障（fault）、启发式退出分列不同终态，且结果附带执行轨迹（:445-458）。
- **为什么**：Polynoia 的宿主 CLI 会话同样存在「agent 说自己完成了」「预算耗尽被截停」「协议/进程故障」三种结局。若 adapters 把截停折叠进成功或统一失败，台账与下游评估会失真。SpecterCore 用一个布尔 + 终态枚举把这件事做得极清晰，成本极低。
- **落点**：`apps/server/polynoia/adapters/claude_code.py`、`adapters/codex.py`、`adapters/opencode.py`、`adapters/acp.py` 的结果组装处 + `runtime/budget.py` 截停路径（路径均已核实存在）。先审计现状：若已区分则本项降级为「补一条设计注释引用此范式」，不改代码。
- **工作量**：审计 0.5 天；如需补齐约 1 天（终态枚举 + 各适配器映射 + 测试）。
- **风险与诚实边界**：各宿主 CLI 的「完成信号」可靠性不同（PAP/ACP 有协议级结束帧，stdout 解析型较弱），三分语义只能在协议信号可信的适配器上成立；不得为凑齐三分而猜测宿主状态。SpecterCore 自己的 eip==0 启发式退出正是「弱信号」的反例，它也因此不把启发式退出计入 cleanExit。

### 7.2 P1（近期对照项，3 项）

**P1-1：能力缺失的结构化诚实降级**

- 借鉴什么：interceptor.ts:69-71——未覆盖能力返回协议内错误码（ERROR_NOT_IMPLEMENTED）+ 发 `core:api:not-implemented` 事件，不抛裸异常不假装成功。
- 为什么：Polynoia 适配器面对「某宿主不支持某工具/某模式」时的行为需要同一纪律，让 agent 与台账都能区分「拒绝」「不支持」「故障」。
- 落点：`apps/server/polynoia/adapters/` 各适配器的能力探测/降级路径、`mcp/approval.py` 的错误分类（均已核实存在）。
- 工作量：审计 0.5 天 + 如需统一错误分类约 1 天。
- 风险与诚实边界：不得与审批拒绝混淆——审批拒绝是策略决定（fail-closed，已强），能力缺失是事实陈述；两者错误码必须分开。

**P1-2：事件契约集中化与监听器隔离对照**

- 借鉴什么：contracts/events.ts 的 KernelEvents 集中表（事件名→payload 类型）+ event-bus.ts 监听器逐个 catch、快照迭代。
- 为什么：Polynoia runtime/events.py 若事件 payload 散落各处定义，schema 漂移不可检测；若主总线监听器异常未隔离，一个 observer 可污染业务流（OpenRath 已 `_isolated`，主总线待核实）。
- 落点：`apps/server/polynoia/runtime/events.py`、`runtime/recorder.py`（已核实存在）。
- 工作量：审计 0.5 天；如需集中事件表约 1-2 天。
- 风险与诚实边界：**不引入 DI 容器/插件拓扑**（Python 单体不需要，kernel 的 container/plugin-registry 整体不借鉴）；台账旁路永不 gate 业务的约束不变——隔离是为了保护业务，不是给台账加权重。同时避开 SpecterCore 的 kernel:stop 零监听器 quirk（clear 后再 emit）。

**P1-3：失败自动 dump 可复盘产物的触发面对照**

- 借鉴什么：engine.ts:124-130——WASM 验证失败自动 dump 模块 hex；run-exe.ts diagnose() 在故障点反汇编。失败现场自动固化为可离线分析的产物。
- 为什么：Polynoia 已有 checkpoints/inspector，但「协议解析失败/审批绑定失败」这类异常是否自动留存原始现场（原始帧、原始参数、SHA256 输入）值得对照。
- 落点：`apps/server/polynoia/runtime/inspector.py`、`runtime/checkpoints.py`、`mcp/approval_policy.py` 失败分支（已核实存在）。
- 工作量：审计 0.5 天 + 补 dump 点约 1 天。
- 风险与诚实边界：dump 内容可能含敏感参数，须走既有脱敏/权限边界；不得因 dump 失败阻断业务（旁路纪律同 OpenRath）。

### 7.3 P2（远期/条件触发）

**无。** 诚实结论：SpecterCore 剩余可学内容（注释即缺陷档案、ArchBackend 零分支纪律）属工程惯例，随 §5/§6 阅读吸收即可，不值得立项；JIT/PE/桥接本体永远无落点（路线差异不会随时间消失）。不制造凑数项。

### 7.4 跨切面影响

| 借鉴项 | 审批链 | OpenRath 台账 | 预算/护栏 | 适配器协议 | 前端 |
| --- | --- | --- | --- | --- | --- |
| P0-1 终态三分 | 无影响 | 终态字段更精确（受益） | 截停终态显式化 | 各适配器结果组装 | 会话状态展示可区分截停 |
| P1-1 诚实降级 | 错误分类不混淆拒绝/缺失 | 新增 not-implemented 事件 | 无影响 | 能力探测路径 | 无 |
| P1-2 事件契约 | 无影响 | 隔离纪律不变 | 无影响 | 无影响 | 无 |
| P1-3 失败 dump | 失败分支留痕 | 旁路写入 | 无影响 | 解析失败现场 | inspector 可视化受益 |

### 7.5 明确不借鉴清单（本方案重心）

| 不借鉴项 | 理由 |
| --- | --- |
| x86/x64 JIT 全管线（decoder/codegen/encoder/engine/executor） | Polynoia 计算在宿主 CLI，不在浏览器；不自研数值内核。约 1.2 万行代码零落点 |
| PE loader/mapper/重定位/TLS/argcount 表 | 不解析 Windows 二进制；547 条表是 HLE 专属成本 |
| SEH、WndProc 嵌套执行、MUI 合并、Inno overlay | Windows 专属机制，无对应问题 |
| GDI 软件光栅/ROP 真值表/OPFS 虚拟盘 | 无浏览器图形/存储需求 |
| patches/probes 二进制补丁（含 cmd cookie 补丁） | 本质是绕过 guest 安全检查的 hack（附录 B 第 1 条），与 Polynoia fail-closed 精神相反，**反面教材** |
| 真实 Windows 二进制 provisioning（builtin-win.ts） | 微软二进制再分发许可风险；Polynoia 无此需求 |
| 更弱的授权语义 | SpecterCore 无审批概念（任何 API 直接放行）；Polynoia 审批已强，只强不弱 |
| DI 容器 + 插件拓扑（kernel/container、plugin-registry） | Python 单体显式装配更简单；仅借鉴事件表与隔离（P1-2） |
| WorkerPool/WebGPU/USB/audio 占位层 | 对方自己都是占位，无蒸馏价值 |
| mapError 正则匹配错误消息字符串 | 脆弱反面教材；Polynoia 应坚持结构化信号判错 |
| 遗留 JS shell 解释器（伪装 Windows 横幅） | 演示级伪装，与产品面诚实口径原则相悖 |
| bench「CI 门禁」注释 | 宣称与 CI 实际不符，无门禁可借鉴 |

### 7.6 落地顺序（与 U 系列对齐）

```text
阶段 1（并行于 U 系列当前迭代，纯审计不改码）
  [审计 A] P0-1 终态语义现状 ──┐
  [审计 B] P1-1 能力缺失路径 ──┼──> 汇总：已覆盖项归档为「架构印证」，
  [审计 C] P1-2 事件契约/隔离 ─┤     缺口项进入阶段 2
  [审计 D] P1-3 失败 dump 面 ──┘
阶段 2（仅对审计确认的缺口，各自独立 ≤1-2 天）
  P0-1 补齐 ──> P1-1 ──> P1-2 ──> P1-3
  （每项完成即更新台账/设计注释；无缺口则本方案以「印证结论」关闭）
不进入任何阶段：§7.5 全部条目
```

---

## 8. 推荐阅读路径

| 顺序 | 文件 | 读什么 | 预计 |
| --- | --- | --- | --- |
| 1 | README.md + docs/ARCHITECTURE.md | 宣称口径（带着附录 B 的核查结论读） | 20 min |
| 2 | packages/core/src/pe/mapper.ts + arch/x86.ts | trap-stub 机制全貌（HLE 的心脏，共 300 行） | 30 min |
| 3 | packages/core/src/jit/trap-dispatcher.ts + api/interceptor.ts | 拦截→归一化→分发→诚实降级（147 行） | 20 min |
| 4 | packages/core/src/jit/executor.ts + engine.ts | 护栏与确定性 fault（239 行） | 30 min |
| 5 | packages/core/src/process/guest-process.ts | 终态语义/patches/probes/interactive（485 行） | 45 min |
| 6 | packages/kernel/src/*.ts + contracts/src/{tokens,events}.ts | 微内核三解耦（约 440 行） | 40 min |
| 7 | packages/core/src/pe/api-arg-counts.ts（抽读注释） | 注释即缺陷档案的实感 | 20 min |
| 8 | packages/ui/src/desktop-controller.tsx:700-780 | cmd 补丁现场（诚实性审计最重要证据） | 15 min |
| 9 | packages/core/src/process/file-dialogs.ts + bridges/fs.ts | 契约桥接两个完整样本 | 40 min |
| 10 | scripts/run-exe.ts | headless 复用与 diagnose 复盘 | 20 min |

---

## 附录 A：关键文件索引

| 文件 | 行数 | 本文引用节 |
| --- | --- | --- |
| packages/core/src/pe/loader.ts | 317 | §3.1 |
| packages/core/src/pe/mapper.ts | 158 | §3.1/3.2 |
| packages/core/src/pe/api-arg-counts.ts | 766（547 条） | §3.2/3.6 |
| packages/core/src/arch/x86.ts / x64.ts | 146 / 152 | §3.2/3.4 |
| packages/core/src/jit/{decoder,codegen,wasm-encoder,engine,executor,cpu,runtime}.ts 等 | decoder 1237 / codegen 459 / encoder 589 / engine 135 / executor 104 / cpu 202 / runtime 126 | §3.3 |
| packages/core/src/jit/trap-dispatcher.ts | 51 | §3.2 |
| packages/core/src/api/{interceptor,handlers,handlers-kernel32,handlers-user32}.ts | 96 / 43 / 754 / 116 | §3.5 |
| packages/core/src/process/guest-process.ts | 485 | §3.7 |
| packages/core/src/process/{seh,gui-bridge,file-dialogs,console-io,startup-handlers}.ts | 650 / 1603 / 193 / 225 / 2192 | §3.7/3.8 |
| packages/kernel/src/{kernel,container,event-bus,plugin-registry}.ts | 128 / 92 / 58 / 70 | §3.9 |
| packages/contracts/src/{tokens,events,di}.ts | 51 / 47 / 44 | §3.9 |
| packages/bridges/src/{fs,raster,handle-table,graphics,usb}.ts | 478 / 435 / 77 / 669 / 93 | §3.10 |
| packages/host/src/{opfs,gpu,worker-pool,audio}.ts | — | §3.10 |
| packages/ui/src/{desktop-controller,builtin-win,apps}.tsx | 822 / 242 / — | §4/附录 B |
| scripts/{run-exe,build-sample-exe,bench,check-argcounts}.ts | 214 / — / — / — | §4/附录 B |
| .github/workflows/{ci,deploy}.yml | — | §1.4/附录 B |

## 附录 B：宣传 vs 实现核查表

| # | 宣称（出处） | 实测 | 判定 |
| --- | --- | --- | --- |
| 1 | README 里程碑：cmd.exe bring-up（只提 x64 剩余缺口），桌面提供「真 cmd」入口 | **x86 cmd 交互依赖 `patches:[{va:0x41dea0,bytes:[0xc3]}]` 把 `__security_check_cookie` 首字节改成 ret**（desktop-controller.tsx:740-746），根因是自认的「JIT string-instruction boundary quirk」栈 cookie 槽溢出；且 commandLine 必须为空（:732-736 注释）、跑的是 SysWOW64 x86 版 | **半真实现/宣传偏差**：绕过安全检查的补丁未在 README 披露，「真 cmd」应表述为「带二进制补丁的受限 cmd」 |
| 2 | README：hello 样例输出 'hello from specter-core!' | 三方漂移：build-sample-exe.ts:86 生成 'hello from specter-core!\n'；仓库内二进制 strings 为 'hello from browser-kernel!'；sample-integration.test.ts 断言后者 | **文档不符**：按 README 重新生成样例会使集成测试失败 |
| 3 | README：~250 个 API argcount 条目 | api-arg-counts.ts 实测 547 条 | **口径漂移/文档滞后**（实现超出宣称，方向良性） |
| 4 | README/arch 注释：argcount 表在 mapper.ts | 实际在 api-arg-counts.ts（mapper.ts:28-30 仅 re-export；x86.ts 头注释同漂移） | **文档滞后** |
| 5 | README：GdiSurface 像素格式 BGRA | raster.ts 实为 0xAARRGGBB | **文档不符** |
| 6 | README：notepad x86+x64 含打开/保存对话框链 | file-dialogs.ts 四变体 hook + OPENFILENAME 写回 + MUI 合并 + 嵌套 WndProc，链路完整 | **真实现** |
| 7 | README：winmine 可玩 | XP 原版二进制 119,808B + rand/srand 专挂 + GetDeviceCaps 32bpp | **真实现** |
| 8 | README：getcpinfo argcount 缺陷注释 | api-arg-counts.ts:186-192 注释存在且内容相符 | **真实现**（引用属实） |
| 9 | docs/ARCHITECTURE.md：dispatch timing 性能锚点 | bench.ts 存在但 ci.yml 不跑 bench；bench 注释自称「CI 下降>5% 阻断」 | **宣传偏差**：性能门禁不存在 |
| 10 | 架构宣称：WorkerPool/GPU 加速 | worker-pool 注册未接线（guest 主线程跑）；gpu.ts 仅初始化 | **诚实简化**（代码标 P3，但架构文档未同步降级表述） |
| 11 | wasm/ 目录 | README 预留说明，无编译产物 | **诚实口径**（明示预留） |
| 12 | MessageBoxW | 恒返 IDOK 不弹框（handlers-user32.ts:15-24） | **演示级**（TODO(P3) 明示，代码诚实） |
| 13 | x64 SEH | seh.ts:89-92 明确 out of scope | **诚实口径** |
| 14 | MemoryManager（core/process/memory-manager.ts） | 独立页图+bump 堆，注释「future WASM JIT can install」，非实际 guest 内存路径 | **诚实简化**（易误读为已接线，需注明） |
| 15 | 遗留 shell「Windows 10.0.22621」横幅 | shared/shell/interpreter.ts 为 JS 解释器伪装横幅；真 cmd 已替换之（apps.tsx 注释） | **遗留演示级** |
| 16 | kernel:stop 生命周期事件 | kernel.ts 先 events.clear() 再 emit，零监听器 | **实现瑕疵**（文档未宣称，审计发现） |
| 17 | decoder 注释引 progress.md session 16 | 该文件不在仓库 | **断链引用**（缺陷档案外部依赖丢失） |
| 18 | 生产代码质量 | gui-bridge.ts 留存 console.log('[GDI-walk]…') 调试日志 | **实现瑕疵** |

**审计总结论**：SpecterCore 的**代码层诚实度高于文档层**——能力边界在代码注释里几乎全部明示（x64 SEH/FPU/MessageBox/GPU），但 README 存在一处实质性隐瞒（cmd 安全检查补丁）、一处会导致测试失败的样例漂移、多处计数/格式滞后。其「真实现」核心（notepad 双架构全链、winmine、SEH x86、Inno、547 条考证表、260 测试含全链路集成）经得起逐行核查，技术可信；引用其里程碑宣称时必须带上本表修正。

---

*本文基于 SpecterCore commit `26e71b5`（2026-09-06）与 Polynoia `feat/tool-approval-modes` 分支撰写，调研日期 2026-11-16。两侧均为活跃开发分支，落地任何借鉴项前请重新核对锚点行号与现状；本文所有「待对照/待核实」项均指 Polynoia 侧现状需在实施审计中确认，而非本文遗漏。*