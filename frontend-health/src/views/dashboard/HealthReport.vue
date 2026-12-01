<template>
  <div class="diet-page">
    <!-- ===== 深壳星轨带 ===== -->
    <div class="db-band" ref="bandRef">
      <div class="db-glow db-glow--1" aria-hidden="true"></div>
      <div class="db-glow db-glow--2" aria-hidden="true"></div>
      <div class="db-top">
        <div class="star-crumbs">
          <span class="crumb-wrap"><button class="crumb-node" @click="go('/dashboard/home')"><span class="nd"><FileText :size="14" /></span>首页</button></span>
          <span class="crumb-wrap"><span class="crumb-link"></span><span class="crumb-node hot"><span class="nd"><FileText :size="14" /></span>健康星报</span></span>
        </div>
        <div class="db-top-right">
          <span class="db-date"><Calendar :size="13" />当前 <b id="p6-cur-label">{{ reportType === 'weekly' ? '周报' : '月报' }}</b></span>
        </div>
      </div>
      <div class="db-const">
        <svg class="db-line" viewBox="0 0 1200 108" preserveAspectRatio="none" aria-hidden="true">
          <path d="M 150 54 C 400 10, 600 10, 700 54 S 900 98, 1050 54 S 1150 10, 1200 54" />
        </svg>
        <div class="db-core-wrap">
          <div class="db-core">
            <span class="star"><FileText :size="19" /></span>
            <span class="tt"><b>健康星报</b><span>HEALTH BRIEFING</span></span>
          </div>
        </div>
        <div v-for="(s, i) in stations" :key="s.nm"
             class="db-station-wrap"
             :style="{ left: stationLeft(i, stations.length) + '%' }"
             @click="switchTab(s.mode)">
          <div class="db-station-float" :style="floatStyle(i)">
            <div class="db-station" :class="{ lit: s.mode === reportType }" :aria-label="s.nm">
              <span class="wb"><component :is="s.icon" :size="16" /></span>
              <span class="nm">{{ s.nm }}</span>
              <span class="ds">{{ s.ds }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ===== 浅芯工作区 ===== -->
    <div class="db-paper" ref="paperRef">
      <!-- 头部 -->
      <div class="m-head" data-anim>
        <div class="sec-t">星报总览 · {{ reportType === 'weekly' ? '本周' : '本月' }}饮食与运动健康报告</div>
        <div class="m-pills">
          <span class="pill"><UserRound :size="12" /><b>{{ userInfo.username || '你' }}</b> · BMI <b>{{ bmi || '--' }}</b></span>
          <button class="pill-btn" :disabled="aiPreparing" @click="askAI">
            <Sparkles :size="12" />{{ aiPreparing ? '整理中...' : 'AI 分析' }}
          </button>
          <button class="pill-btn" @click="go('/dashboard/recipe-library')">
            <ChefHat :size="12" />菜谱
          </button>
          <button class="pill-btn" @click="doPrint">
            <Printer :size="12" />打印
          </button>
          <button class="pill-btn save" @click="saveReport">
            <Download :size="12" />保存本期{{ reportType === 'weekly' ? '周报' : '月报' }}
          </button>
        </div>
      </div>

      <div v-if="loadIssues.length" class="rpt-load-warn" role="alert" data-anim>
        <AlertTriangle :size="14" />
        <div>
          <b>本期报告有数据加载失败</b>
          <span>{{ loadIssues.join('；') }}。缺失部分不会按 0 计算，相关指标会标注为数据不足。</span>
        </div>
        <button type="button" :disabled="loading" @click="loadAll">{{ loading ? '重试中…' : '重新加载' }}</button>
      </div>

      <!-- 记录覆盖范围：结论只覆盖已记录日，未记录日不补 0 -->
      <div class="rpt-scope" :class="scopeClass" role="status" data-anim>
        <div class="rs-head">
          <Info :size="13" />
          <b>记录覆盖范围</b>
          <span>{{ R.coverage.recordedDays }}/{{ R.coverage.windowDays || (reportType === 'weekly' ? 7 : 30) }} 天有饮食记录</span>
          <em v-if="!R.coverage.sufficient">数据不足，不下整周结论</em>
        </div>
        <p>{{ R.coverage.statement }}</p>
        <div class="rs-meta">
          <span>未记录日：{{ R.coverage.unrecordedDates.length ? R.coverage.unrecordedDates.join('、') : '无' }}</span>
          <span>热量数据完整：{{ R.coverage.calorieKnownDays }} 天</span>
          <span v-if="R.coverage.failedDays > 0">加载失败 {{ R.coverage.failedDays }} 天（按未记录处理，不补 0）</span>
        </div>
      </div>

      <div class="rpt-top" data-anim>
        <div class="rpt-card">
          <div class="rh"><CalendarCheck :size="14" />{{ reportType === 'weekly' ? '本周' : '本月' }}饮食记录</div>
          <template v-if="reportType === 'weekly'">
            <div class="rpt-heat">
              <i v-for="(c, i) in weekHeatCells" :key="'w'+i" :class="c.checked ? 'lv1' : ''"></i>
            </div>
            <div class="rpt-heat-row"><span>一</span><span>{{ weekHeatCells.filter(c=>c.checked).length }} / {{ weekHeatCells.length }} 天</span><span>日</span></div>
          </template>
          <template v-else>
            <div class="rpt-heat-month">
              <span v-for="(c, i) in monthHeatCells" :key="'m'+i" class="mc" :class="[c.placeholder ? 'ph' : (c.checked ? 'lv1' : '')]">{{ c.day || '' }}</span>
            </div>
            <div class="rpt-heat-row"><span>月初</span><span>{{ monthHeatCells.filter(c=>c.checked).length }} / {{ monthHeatCells.filter(c=>!c.placeholder).length }} 天</span><span>月末</span></div>
          </template>
        </div>
        <div class="rpt-card">
          <div class="rh"><Scale :size="14" />体重对比</div>
          <div class="rpt-cmp">
            <div class="rr"><span>最高体重</span><b>{{ wCmp.max }} kg</b></div>
            <div class="rr"><span>最低体重</span><b>{{ wCmp.min }} kg</b></div>
            <div class="rr"><span>周期变化</span><b :class="wCmp.diff <= 0 ? 'down' : 'up'">{{ wCmp.diff > 0 ? '+' : '' }}{{ wCmp.diff }} kg</b></div>
            <div class="rr"><span>日均波动</span><b>{{ wCmp.avg }} kg</b></div>
          </div>
        </div>
        <div class="rpt-card">
          <div class="rh"><Dumbbell :size="14" />运动汇总</div>
          <div class="rpt-cmp">
            <div class="rr"><span>运动天数</span><b>{{ exCmp.days }} 天</b></div>
            <div class="rr"><span>总时长</span><b>{{ exCmp.totalMin }} min</b></div>
            <div class="rr"><span>平均每次</span><b>{{ exCmp.avgMin }} min</b></div>
            <div class="rr"><span>消耗热量</span><b>{{ exCmp.totalKcal }} kcal</b></div>
          </div>
        </div>
      </div>

      <!-- 体重趋势图 + 营养达标 -->
      <div class="m-blocks" data-anim>
        <div class="m-block">
          <div class="bl-head"><b>体重趋势</b><span>{{ reportType === 'weekly' ? '本周 7 天' : '本月记录' }}</span></div>
          <div class="chart-box" role="img" :aria-label="weightChartAlt" v-html="weightChartSvg"></div>
        </div>
        <div class="m-block">
          <div class="bl-head"><b>营养达标</b><span>蛋白质 / 脂肪 / 碳水</span></div>
          <div class="rpt-donut-row">
            <div v-for="(n, i) in nutriList" :key="'n'+i" class="rpt-donut">
              <svg viewBox="0 0 56 56">
                <circle cx="28" cy="28" r="22" fill="none" stroke="rgba(184,134,59,.15)" stroke-width="5" />
                <circle cx="28" cy="28" r="22" fill="none" :stroke="donutColor(n.level)" stroke-width="5"
                  :stroke-dasharray="donutCirc" :stroke-dashoffset="donutOffset(n.pct)"
                  transform="rotate(-90 28 28)" stroke-linecap="round" />
              </svg>
              <div class="dn">{{ n.avgText }}<small>/{{ n.target }}</small></div>
              <div class="dl">{{ n.name }} {{ n.unit }}</div>
              <span class="dt" :class="n.level" :title="n.statusText">{{ n.statusText }}</span>
            </div>
          </div>
          <div class="sec-label">BMR 比例</div>
          <div style="font-size:11px;color:var(--txt);margin-top:6px">
            {{ bmrData.basisDays ? '有记录日均' : '日均' }} <b style="font-family:'Noto Serif SC',serif">{{ bmrData.avgKcal }}</b> kcal / BMR <b style="font-family:'Noto Serif SC',serif">{{ bmrData.bmr }}</b> kcal = <b style="color:#B8863B;font-family:'Noto Serif SC',serif">{{ bmrData.ratioText }}</b>
            <span style="display:inline-block;font-size:9px;font-weight:700;padding:1px 7px;border-radius:99px;" :style="bmrStatusStyle">{{ bmrData.statusText }}</span>
            <div v-if="!R.coverage.fullWindow" style="font-size:9.5px;color:rgba(42,38,32,.45);margin-top:3px">
              仅基于 {{ bmrData.basisDays }} 天完整热量记录，不代表整{{ reportType === 'weekly' ? '周' : '月' }}
            </div>
          </div>
        </div>
      </div>

      <!-- 目标进度 + vs 上期 -->
      <div class="m-blocks" data-anim>
        <div class="m-block">
          <div class="bl-head"><b>目标进度</b><span>体重管理目标</span></div>
          <div class="rpt-goal-track">
            <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:4px">
              <span style="color:rgba(42,38,32,.5)">目标进度</span>
              <span style="font-family:'Noto Serif SC',serif;font-weight:900;color:#B8863B">{{ goalData.progressPct }}<small style="font-size:10px">%</small></span>
            </div>
            <div class="rpt-goal-bar"><div class="rpt-goal-fill" :style="{ width: goalData.progressPct + '%' }"></div></div>
            <div class="rpt-goal-ticks"><span>{{ goalData.start }} kg</span><span class="cur">{{ goalData.current }} kg</span><span>目标 {{ goalData.target }} kg</span></div>
            <div style="margin-top:8px;font-size:10.5px;color:rgba(42,38,32,.5)">已减 <b style="color:#2F7D5B">{{ goalData.lost }} kg</b> · {{ goalData.left > 0 ? '还差 ' + goalData.left + ' kg' : '恭喜达成目标' }}</div>
          </div>
        </div>
        <div class="m-block">
          <div class="bl-head"><b>vs 上期</b><span>对比上周 / 上月</span></div>
          <div class="rpt-vs">
            <div class="rpt-vs-cell">
              <div class="k">饮食记录天数</div>
              <div class="v">{{ vsData.checkin.cur }}<small> / 上期 {{ vsData.checkin.prev }}</small></div>
              <div class="t" :class="vsData.checkin.diff >= 0 ? 'up' : 'down'">较上期 {{ vsData.checkin.diff >= 0 ? '+' : '' }}{{ vsData.checkin.diff }} 天</div>
            </div>
            <div class="rpt-vs-sep"></div>
            <div class="rpt-vs-cell">
              <div class="k">有记录日均热量</div>
              <div class="v">{{ vsData.cal.comparable ? vsData.cal.cur : '—' }}<small v-if="vsData.cal.comparable">kcal</small></div>
              <div class="t" :class="vsData.cal.comparable ? (vsData.cal.diff <= 0 ? 'up' : 'down') : 'muted'">{{ vsData.cal.diffText }}</div>
            </div>
            <div class="rpt-vs-sep"></div>
            <div class="rpt-vs-cell">
              <div class="k">运动时长</div>
              <div class="v">{{ vsData.ex.cur }}<small>min</small></div>
              <div class="t" :class="vsData.ex.diff >= 0 ? 'up' : 'down'">较上期 {{ vsData.ex.diff >= 0 ? '+' : '' }}{{ vsData.ex.diff }} min</div>
            </div>
          </div>
        </div>
      </div>

      <!-- 周报订阅：时间/渠道可选，暂停与取消落库，重启后仍生效 -->
      <div class="m-block rpt-sub" data-anim>
        <div class="bl-head">
          <b>周报订阅</b>
          <span>{{ subStatusText }}<template v-if="sub.last_sent_week"> · 上次发送 {{ sub.last_sent_week }}</template></span>
        </div>
        <div class="sub-row">
          <label>发送日
            <select v-model.number="subForm.weekday" :disabled="subBusy">
              <option v-for="(w, i) in WEEKDAYS" :key="w" :value="i + 1">{{ w }}</option>
            </select>
          </label>
          <label>时间
            <select v-model.number="subForm.hour" :disabled="subBusy">
              <option v-for="h in 24" :key="h" :value="h - 1">{{ String(h - 1).padStart(2, '0') }}:00</option>
            </select>
          </label>
          <label>渠道
            <select v-model="subForm.channel" :disabled="subBusy">
              <option v-for="c in subChannels" :key="c.channel" :value="c.channel">
                {{ c.label }}{{ c.connected ? '' : '（未接通）' }}
              </option>
            </select>
          </label>
        </div>
        <div class="sub-note" :class="{ warn: !subChannelConnected }">
          {{ subChannelConnected
            ? '站内周报会写入投递记录，可在下方查看；同一周只发一次。'
            : '未接通真实渠道：当前只保存订阅状态，不会伪造发送成功。' }}
        </div>
        <div class="sub-actions">
          <button class="sub-btn primary" :disabled="subBusy || sub.status === 'cancelled'" @click="saveSub">
            {{ sub.subscribed ? '保存订阅' : '开启订阅' }}
          </button>
          <button v-if="sub.status === 'active'" class="sub-btn" :disabled="subBusy" @click="setSubAction('pause')">暂停</button>
          <button v-if="sub.status === 'paused'" class="sub-btn" :disabled="subBusy" @click="setSubAction('resume')">恢复</button>
          <button v-if="sub.subscribed && sub.status !== 'cancelled'" class="sub-btn danger" :disabled="subBusy" @click="setSubAction('cancel')">取消订阅</button>
        </div>
        <div class="sub-note">
          状态：{{ subStatusText }} · 时区：{{ sub.timezone || 'Asia/Shanghai' }}
          <template v-if="sub.status === 'cancelled'"> · 取消后不会再发送周报</template>
          <template v-else-if="sub.status === 'paused'"> · 暂停期间不会发送，恢复后按计划继续</template>
        </div>
        <div v-if="recentDeliveries.length" class="sub-deliveries">
          <div v-for="d in recentDeliveries" :key="d.iso_week" class="sub-delivery">
            <div class="sub-delivery-row">
              <b>{{ d.iso_week }} 投递</b>
              <span>{{ d.channel === 'in_app' ? '站内消息' : d.channel }} · {{ deliveryStatusText(d.status) }}</span>
              <span v-if="d.reason && d.status !== 'delivered'">{{ d.reason }}</span>
            </div>
            <details v-if="d.status === 'delivered' && d.report?.summary" class="sub-delivery-report">
              <summary>查看周报<span v-if="d.report.period?.since && d.report.period?.until"> · {{ d.report.period.since }} 至 {{ d.report.period.until }}</span></summary>
              <p>{{ d.report.summary }}</p>
              <ul v-if="d.report.highlights?.length">
                <li v-for="(line, i) in d.report.highlights" :key="i">{{ line }}</li>
              </ul>
              <ul v-if="d.report.suggestions?.length">
                <li v-for="(line, i) in d.report.suggestions" :key="i">{{ line }}</li>
              </ul>
            </details>
          </div>
        </div>
      </div>

      <!-- 定时提醒：按用户时区到点触发，站内记录与后台一致 -->
      <div class="m-block rpt-sub rpt-reminder" data-anim>
        <div class="bl-head">
          <b>定时提醒</b>
          <span>{{ reminderEnabled ? (reminders.length ? `${reminders.length} 条` : '尚未创建') : '功能未启用' }}</span>
        </div>
        <div v-if="!reminderEnabled" class="sub-note warn">
          提醒功能未启用（REMINDER_SCHEDULE_ENABLED=false）。已有提醒仍可查看和取消，但不会到点触发。
        </div>
        <div class="sub-row">
          <label>标题<input v-model="reminderForm.title" type="text" maxlength="120" placeholder="如：喝水" :disabled="reminderBusy" /></label>
          <label class="grow">内容<input v-model="reminderForm.message" type="text" maxlength="1000" placeholder="如：该喝一杯水了" :disabled="reminderBusy" /></label>
        </div>
        <div class="sub-row">
          <label>日期<input v-model="reminderForm.start_date" type="date" :disabled="reminderBusy" /></label>
          <label>重复
            <select v-model="reminderForm.repeat" :disabled="reminderBusy">
              <option value="once">仅一次</option>
              <option value="daily">每天</option>
            </select>
          </label>
          <label>时间<input v-model="reminderForm.time" type="time" :disabled="reminderBusy" /></label>
          <label>时区
            <select v-model="reminderForm.timezone" :disabled="reminderBusy">
              <option value="Asia/Shanghai">Asia/Shanghai</option>
              <option value="UTC">UTC</option>
              <option value="Asia/Tokyo">Asia/Tokyo</option>
              <option value="Europe/London">Europe/London</option>
              <option value="America/New_York">America/New_York</option>
            </select>
          </label>
        </div>
        <div class="sub-row">
          <label>渠道
            <select v-model="reminderForm.channel" :disabled="reminderBusy">
              <option v-for="c in reminderChannels" :key="c.channel" :value="c.channel">
                {{ c.label }}{{ c.connected ? '' : '（未接通）' }}
              </option>
            </select>
          </label>
          <label>静默起
            <select v-model.number="reminderForm.quiet_start_hour" :disabled="reminderBusy">
              <option :value="null">不启用</option>
              <option v-for="h in 24" :key="'qs'+h" :value="h - 1">{{ String(h - 1).padStart(2, '0') }}:00</option>
            </select>
          </label>
          <label>静默止
            <select v-model.number="reminderForm.quiet_end_hour" :disabled="reminderBusy || reminderForm.quiet_start_hour === null">
              <option v-for="h in 24" :key="'qe'+h" :value="h - 1">{{ String(h - 1).padStart(2, '0') }}:00</option>
            </select>
          </label>
        </div>
        <div class="sub-note" :class="{ warn: !reminderChannelConnected }">
          {{ reminderChannelConnected
            ? '站内提醒到点后写入触发记录，可在下方查看；同一时点只触发一次。'
            : '该渠道未接通：到点只记录 not_connected，不会伪造发送成功。' }}
          <template v-if="reminderForm.quiet_start_hour !== null">
            静默时段 {{ reminderForm.quiet_start_hour }}:00–{{ reminderForm.quiet_end_hour }}:00（可跨零点），落在其中的提醒整次跳过。
          </template>
        </div>
        <div class="sub-actions">
          <button class="sub-btn primary" :disabled="reminderBusy || !reminderEnabled" @click="saveReminder">创建提醒</button>
        </div>

        <div v-if="reminders.length" class="sub-deliveries">
          <div v-for="item in reminders" :key="item.schedule.reminder_id" class="sub-delivery">
            <div class="sub-delivery-row">
              <b>{{ item.schedule.title }}</b>
              <span>{{ reminderScheduleStatus(item.schedule.status) }} · {{ reminderRepeatText(item.schedule) }}</span>
              <span v-if="item.next_due_local">下次 {{ formatReminderTime(item.next_due_local) }}</span>
            </div>
            <div class="sub-delivery-row">
              <span>{{ item.schedule.message }}</span>
              <span>渠道：{{ reminderChannelLabel(item.schedule.channel) }}<template v-if="!item.channel_connected">（未接通，只记录状态）</template></span>
            </div>
            <div v-if="item.schedule.last_skip_reason" class="sub-note warn">
              最近判定：{{ reminderReasonText(item.schedule.last_skip_reason) }}
            </div>
            <div v-if="item.occurrences.length" class="sub-deliveries">
              <div v-for="o in item.occurrences" :key="o.id" class="sub-delivery-row">
                <span>{{ o.occurrence_key }} · {{ reminderResultText(o.status) }}</span>
                <span v-if="o.reason">{{ reminderReasonText(o.reason) }}</span>
              </div>
            </div>
            <div v-else class="sub-note">还没有触发记录。到点后这里会显示真实结果。</div>
            <div class="sub-actions">
              <button v-if="item.schedule.status === 'active'" class="sub-btn" :disabled="reminderBusy" @click="reminderAction('cancel', item)">取消</button>
              <button v-if="item.schedule.status === 'active'" class="sub-btn" :disabled="reminderBusy" @click="reminderAction('complete', item)">标记完成</button>
            </div>
          </div>
        </div>
      </div>

      <!-- 健康总结 -->
      <div class="m-block" data-anim>
        <div class="bl-head"><b>健康总结</b><span>{{ reportType === 'weekly' ? '本周' : '本月' }}</span></div>
        <ul class="rpt-advice">
          <li v-for="(a, i) in adviceList" :key="'a'+i">
            <component :is="a.icon" :size="14" :style="{ color: a.color }" />
            <span>{{ a.text }}</span>
          </li>
        </ul>
      </div>

      <!-- 文章推荐 -->
      <div v-if="articleRec" class="rpt-article" data-anim @click="go('/dashboard/article-detail/' + articleRec.id)">
        <div class="ar-ic"><BookOpen :size="18" /></div>
        <div>
          <div class="ar-tag">为你推荐 · 科普文章</div>
          <div class="ar-title">{{ articleRec.title }}</div>
          <div class="ar-desc">{{ articleRec.summary }}</div>
        </div>
      </div>

      <div id="p6-toast"></div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onScopeDispose, watch, reactive } from 'vue'
import { useRouter } from 'vue-router'
import {
  Download, Calendar, CalendarDays, Sparkles, ChefHat, Printer,
  CalendarCheck, Scale, Dumbbell, TrendingDown, Apple, Flame, BookOpen,
  User, UserRound, Target, ClipboardList, AlertTriangle, CheckCircle, Info,
  FileText, Loader2
} from 'lucide-vue-next'
import { useUserStore, type User as UserInfo } from '@/stores/user'
import { api } from '@/api'
import { localDateString } from '@/utils/date'
import { getIdentityGeneration, onIdentityChange } from '@/utils/storage'
import { errorText } from '@/utils/apiError'
import { calcBmr, calcBmi, bmiBand } from '@/utils/bodyMetrics'
// docs/211/213：记录覆盖与判定依据统一复用 nutritionStatus 的 status_basis 口径，
// 不再在这里另造一套"有没有数据"的判断。
import { hasDietRecords, statusBasisOf, calorieBasisOf, valueOf } from '@/utils/nutritionStatus'

const router = useRouter()
const userStore = useUserStore()
const reportType = ref<'weekly' | 'monthly'>('weekly')
const loading = ref(false)
const loadIssues = ref<string[]>([])
const bandRef = ref<HTMLElement | null>(null)
const paperRef = ref<HTMLElement | null>(null)

const userInfo = computed(() => userStore.user || ({} as UserInfo))
// 人群标签：user.crowd_type 存短名（普通人/健身/老年/...），文章 audience 存长名（普通人群/健身人群/老年人/...）
const CROWD_LABEL_MAP: Record<string, string> = {
  '普通人': '普通人群', '健身': '健身人群', '老年': '老年人',
  '孕妇': '孕妇', '青少年': '青少年', '糖尿病': '糖尿病患者',
}
const crowdTypeText = computed(() => {
  const raw = (userInfo.value as any).crowd_type || (userInfo.value as any).crowdType || '普通人'
  return CROWD_LABEL_MAP[raw] || raw || '普通人群'
})

const bmi = computed(() => {
  const v = calcBmi(userInfo.value.weight, userInfo.value.height)
  return v == null ? '' : v.toFixed(1)
})

function fmtDate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return y + '-' + m + '-' + day
}

/* -------------------- 星轨带数据球 -------------------- */
const stations = computed(() => [
  { nm: '周报', ds: '7天 · ' + R.checkinSet.size + '天打卡', icon: Calendar, mode: 'weekly' as const },
  { nm: '月报', ds: '30天 · ' + R.checkinSet.size + '天打卡', icon: CalendarDays, mode: 'monthly' as const },
])
function stationLeft(i: number, total: number): number {
  if (total <= 1) return 50
  return 28 + (i * 44) / (total - 1)
}
function floatStyle(i: number) {
  const durations = [4.6, 5.2]
  const delays = [-0.3, -1.2]
  return { animation: `tpFloat ${durations[i % 2]}s ease-in-out ${delays[i % 2]}s infinite alternate` }
}

/* -------------------- 数据：真实 API -------------------- */
interface ReportCoverage {
  windowDays: number
  recordedDays: number
  prevRecordedDays: number
  recordedDates: string[]
  unrecordedDates: string[]
  failedDays: number
  calorieKnownDays: number
  sufficient: boolean
  fullWindow: boolean
  statement: string
}
interface ReportShape {
  checkinSet: Set<string>
  prevCheckin: number
  weights: Array<{ date: string; weight: number }>
  weightPred: Array<{ date: string; weight: number }>
  calories: number
  prevCalories: number
  coverage: ReportCoverage
  nutrients: Array<{ name: string; key: string; unit: string; avg: number | null; knownDays: number; totalDays: number; targetMin: number; targetMax: number }>
  exercise: { days: number; totalMin: number; totalKcal: number; prevMin: number }
  bmr: number
  startWeight: number
  targetWeight: number
  articleRec?: { id: number; title: string; summary: string }
  advice: string[]
}
const R = reactive<ReportShape>({
  checkinSet: new Set(),
  prevCheckin: 0,
  weights: [],
  weightPred: [],
  calories: 0,
  prevCalories: 0,
  coverage: {
    windowDays: 0, recordedDays: 0, prevRecordedDays: 0,
    recordedDates: [], unrecordedDates: [], failedDays: 0,
    calorieKnownDays: 0, sufficient: false, fullWindow: false,
    statement: '正在加载记录覆盖范围…',
  },
  nutrients: [
    { name: '蛋白质', key: 'protein', unit: 'g', avg: null, knownDays: 0, totalDays: 0, targetMin: 65, targetMax: 78 },
    { name: '脂肪', key: 'fat', unit: 'g', avg: null, knownDays: 0, totalDays: 0, targetMin: 52, targetMax: 65 },
    { name: '碳水化合物', key: 'carb', unit: 'g', avg: null, knownDays: 0, totalDays: 0, targetMin: 195, targetMax: 260 },
    { name: '膳食纤维', key: 'dietFiber', unit: 'g', avg: null, knownDays: 0, totalDays: 0, targetMin: 20, targetMax: 35 },
  ],
  exercise: { days: 0, totalMin: 0, totalKcal: 0, prevMin: 0 },
  bmr: 0,
  startWeight: 0,
  targetWeight: 0,
  advice: [],
})

const loadAll = async () => {
  loading.value = true
  try {
    // 周报/月报每次进入直接拉取真实数据，不使用 useReportCache：
    // fetchReport 无返回值会缓存 undefined，导致二次加载命中"空缓存"跳过请求，页面显示全空
    await fetchReport()
  } finally { loading.value = false }
}

async function fetchReport() {
  const days = reportType.value === 'weekly' ? 7 : 30
  const today = new Date()
  const dates: string[] = []
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(today); d.setDate(today.getDate() - i); dates.push(fmtDate(d))
  }
  const startDate = dates[0], endDate = dates[dates.length - 1]
  const prevDates: string[] = []
  for (let i = days * 2 - 1; i >= days; i--) {
    const d = new Date(today); d.setDate(today.getDate() - i); prevDates.push(fmtDate(d))
  }
  const uid: number = (userInfo.value as any).user_id || (userInfo.value as any).userId || (userInfo.value as any).id || 1

  const analyses = await Promise.all(dates.map(d => api.diet.analyze(d).catch(() => null))).catch(() => []) as any[]
  const prevAnalyses = await Promise.all(prevDates.map(d => api.diet.analyze(d).catch(() => null))).catch(() => []) as any[]
  const issues: string[] = []
  const failedDays = analyses.filter(a => !a).length
  const prevFailedDays = prevAnalyses.filter(a => !a).length
  if (failedDays > 0) issues.push(`本期有 ${failedDays}/${days} 天营养分析加载失败`)
  if (prevFailedDays > 0) issues.push(`上期有 ${prevFailedDays}/${days} 天营养分析加载失败`) 
  const exerciseRecords = await api.exercise.recordsRange(startDate, endDate).catch(() => []) as any[]
  const prevExerciseRecords = await api.exercise.recordsRange(prevDates[0], prevDates[prevDates.length - 1]).catch(() => []) as any[]
  const metricsList = await api.metrics.range(uid, startDate, endDate).catch(() => []) as any[]
  const predictRes = await api.metrics.predict(uid, 7).catch(() => null)
  const articlesList = await api.article.list({ limit: 30 }).catch(() => ({ list: [] })) as any

  // 记录天数只认"有饮食记录"，不能拿热量>0 或运动打卡冒充饮食覆盖。
  const dietSet = new Set<string>()
  dates.forEach((date, idx) => {
    const a = analyses[idx]
    if (a && hasDietRecords(a)) dietSet.add(date)
  })
  R.checkinSet = dietSet

  const prevCheckinSet = new Set<string>()
  prevAnalyses.forEach((a, idx) => {
    if (a && hasDietRecords(a)) prevCheckinSet.add(prevDates[idx])
  })
  R.prevCheckin = prevCheckinSet.size

  const exDates = new Set(exerciseRecords.map((r: any) => String(r.recordDate || '').slice(0, 10)))

  const sortedWeights = (metricsList || [])
    .filter((m: any) => Number(m.weight) > 0)
    .map((m: any) => ({ date: String(m.recordDate || '').slice(0, 10), weight: Number(m.weight) }))
    .sort((a, b) => a.date.localeCompare(b.date))
  R.weights = sortedWeights

  if (predictRes && Array.isArray((predictRes as any).predictions) && (predictRes as any).predictions.length) {
    R.weightPred = (predictRes as any).predictions
      .filter((p: any) => p && p.date && p.weight)
      .slice(0, reportType.value === 'weekly' ? 2 : 7)
      .map((p: any) => ({ date: String(p.date).slice(0, 10), weight: +Number(p.weight).toFixed(1) }))
  }

  // 有记录天数 ≠ 有完整营养数据天数：前者由 coverage.items_total 决定，
  // 后者只认 statusBasisOf==='complete'（复用 docs/211 的口径）。
  const dietAnalyses = analyses.filter((a: any) => a && hasDietRecords(a)) as any[]
  const calorieComplete = analyses.filter((a: any) =>
    a && calorieBasisOf(a) === 'complete' &&
    valueOf(a.total?.calorie ?? a.totalCalories) != null
  ) as any[]
  R.calories = calorieComplete.length > 0
    ? Math.round(calorieComplete.reduce((s, a) => s + Number(a.total?.calorie ?? a.totalCalories), 0) / calorieComplete.length)
    : 0
  const prevCalorieComplete = prevAnalyses.filter((a: any) =>
    a && calorieBasisOf(a) === 'complete' &&
    valueOf(a.total?.calorie ?? a.totalCalories) != null
  ) as any[]
  R.prevCalories = prevCalorieComplete.length > 0
    ? Math.round(prevCalorieComplete.reduce((s, a) => s + Number(a.total?.calorie ?? a.totalCalories), 0) / prevCalorieComplete.length)
    : 0

  const recordedDates = dates.filter(d => dietSet.has(d))
  const unrecordedDates = dates.filter(d => !dietSet.has(d))
  const calorieKnownDays = calorieComplete.length
  const recordedDays = dietSet.size
  const MIN_CONCLUSION_DAYS = 3
  const sufficient = recordedDays >= MIN_CONCLUSION_DAYS && calorieKnownDays >= MIN_CONCLUSION_DAYS
  const fullWindow = recordedDays === dates.length
  const span = dates.length ? `${dates[0]} 至 ${dates[dates.length - 1]}` : '本周期'
  const periodName = reportType.value === 'weekly' ? '本周' : '本月'
  let statement = ''
  if (!dates.length || failedDays >= dates.length) {
    statement = `${periodName}（${span}）数据加载失败，数据不足，无法判断摄入水平。`
  } else if (recordedDays === 0) {
    statement = `${periodName}（${span}）${dates.length} 天均无饮食记录，数据不足，无法判断摄入水平（未记录不等于未进食）。`
  } else if (!fullWindow) {
    statement = `${periodName}（${span}）${dates.length} 天中仅 ${recordedDays} 天有饮食记录；以下结论仅覆盖这 ${recordedDays} 天，未记录日不代表未进食。`
  } else if (calorieKnownDays < recordedDays) {
    statement = `${periodName}（${span}）${dates.length} 天均有饮食记录，但热量数据仅 ${calorieKnownDays} 天完整；数据不足，不对整${reportType.value === 'weekly' ? '周' : '月'}摄入高低下结论。`
  } else {
    statement = `${periodName}（${span}）${dates.length} 天均有饮食记录，结论覆盖完整周期。`
  }
  if (failedDays > 0 && recordedDays > 0) {
    statement += `另有 ${failedDays} 天数据加载失败，按未记录处理。`
  }
  R.coverage = {
    windowDays: dates.length,
    recordedDays,
    prevRecordedDays: prevCheckinSet.size,
    recordedDates,
    unrecordedDates,
    failedDays,
    calorieKnownDays,
    sufficient,
    fullWindow,
    statement,
  }

  const nutrientKeysMap: Record<string, string> = { protein: 'protein', fat: 'fat', carb: 'carb', dietFiber: 'dietFiber' }
  R.nutrients = R.nutrients.map(n => {
    const last = dietAnalyses[dietAnalyses.length - 1]
    const recs: any = last?.recommendations || last?.user || {}
    let min = recs[n.key + 'Min'] ?? recs[nutrientKeysMap[n.key] + 'Min'] ?? n.targetMin
    let max = recs[n.key + 'Max'] ?? recs[nutrientKeysMap[n.key] + 'Max'] ?? n.targetMax
    if (!min || !max || max <= min) { min = n.targetMin; max = n.targetMax }
    // 缺失不等于 0：只对 status_basis=complete 的日期求平均；缺失日不补 0。
    const knownValues = dietAnalyses
      .filter(a => statusBasisOf(a, n.key) === 'complete')
      .map(a => valueOf(a.total?.[n.key] ?? a.totalNutrients?.[n.key]))
      .filter((v): v is number => v != null)
    const avg = knownValues.length > 0
      ? Math.round(knownValues.reduce((s, v) => s + v, 0) / knownValues.length)
      : null
    return { ...n, avg, knownDays: knownValues.length, totalDays: dietAnalyses.length, targetMin: min, targetMax: max }
  })

  const exDays = exDates.size
  const totalMin = exerciseRecords.reduce((s: number, r: any) => s + (Number(r.durationMin) || 0), 0)
  const totalKcal = exerciseRecords.reduce((s: number, r: any) => s + (Number(r.caloriesBurned) || 0), 0)
  const prevMin = prevExerciseRecords.reduce((s: number, r: any) => s + (Number(r.durationMin) || 0), 0)
  R.exercise = { days: exDays, totalMin, totalKcal, prevMin }
  R.bmr = calcBmr(
    (userInfo.value as any)?.weight,
    (userInfo.value as any)?.height,
    (userInfo.value as any)?.age,
    (userInfo.value as any)?.gender,
  ) ?? 0
  const tw = Number((userInfo.value as any).targetWeight)
  R.targetWeight = tw || 0
  R.startWeight = R.weights.length > 0 ? Math.max(...R.weights.map(w => w.weight)) : 0

  // 少于 3 天有记录时不做整周高低结论；营养素还要自身覆盖完整。
  const canConclude = R.coverage.recordedDays >= MIN_CONCLUSION_DAYS
  const overList = canConclude
    ? R.nutrients.filter(n => n.avg != null && n.avg > 0 && n.knownDays === n.totalDays && n.avg / n.targetMax > 1.05)
    : []
  const lowList = canConclude
    ? R.nutrients.filter(n => n.avg != null && n.avg > 0 && n.knownDays === n.totalDays && n.avg / n.targetMin < 0.85)
    : []
  const keyword = (overList[0] || lowList[0])?.name
  // 人群匹配优先：先取当前用户人群的文章，其次营养关键词匹配，最后回退最新文章
  const articleArr = articlesList?.list || articlesList || []
  const crowdRecs = articleArr.filter((a: any) => String(a.audience || '') === crowdTypeText.value)
  const kwMatch = (list: any[]) => list.find((a: any) =>
    keyword && (String(a.title || '').includes(keyword) || String(a.summary || '').includes(keyword) || String(a.topic || '').includes(keyword))
  )
  let matched = kwMatch(crowdRecs) || crowdRecs[0] || kwMatch(articleArr) || articleArr[0]
  if (matched) {
    R.articleRec = {
      id: Number(matched.id),
      title: matched.title || (keyword ? keyword + '摄入调整建议' : '健康饮食指南'),
      summary: matched.summary || matched.abstract || (
        overList[0] ? `控制每日${overList[0].name}量，避免超标带来的健康风险`
        : lowList[0] ? `科学补充${lowList[0].name}，优化饮食结构` : '均衡营养，科学管理每日饮食'
      ),
    }
  } else {
    const defTitle = keyword
      ? (overList[0] ? `${keyword}摄入过高的风险与应对` : lowList[0] ? `${keyword}不足该如何补充` : '健康生活指南')
      : '健康饮食科普'
    R.articleRec = {
      id: 0,
      title: defTitle,
      summary: overList[0]
        ? `控制每日${overList[0].name}量，避免超标带来的健康风险`
        : lowList[0]
          ? `科学补充${lowList[0].name}，优化饮食结构`
          : '均衡营养，科学管理每日饮食',
    }
  }

  const advice: string[] = []
  const checkinRate = Math.round((R.coverage.recordedDays / (dates.length || 7)) * 100)
  advice.push(`本周饮食记录 ${R.coverage.recordedDays}/${dates.length || 7} 天，覆盖率 ${checkinRate}%，${checkinRate >= 80 ? '记录比较完整。' : checkinRate >= 50 ? '整体不错，争取天天都记录。' : '记录偏少，数据越完整分析越可靠。'}`)
  if (!canConclude) {
    advice.push(`本周仅 ${R.coverage.recordedDays} 天有记录（少于 ${MIN_CONCLUSION_DAYS} 天），数据不足，不做整周摄入高低判断；未记录日不代表未进食。`)
  }
  const scopePrefix = R.coverage.fullWindow ? '本周' : `已记录的 ${R.coverage.recordedDays} 天里`
  overList.forEach(n => {
    const cfg = NUTRI_ADVICE[n.name]?.over ?? DEFAULT_NUTRI_OVER
    advice.push(`${scopePrefix}${n.name}摄入偏高（${fmtNutrientPct(n,'over')}%），建议${cfg.text}。`)
  })
  lowList.forEach(n => {
    const cfg = NUTRI_ADVICE[n.name]?.low ?? DEFAULT_NUTRI_LOW
    advice.push(`${scopePrefix}${n.name}摄入偏低（${fmtNutrientPct(n,'low')}%），建议${cfg.text}。`)
  })
  R.nutrients.forEach(n => {
    if (n.avg == null) {
      advice.push(`已记录的 ${R.coverage.recordedDays} 天里，${n.name}没有完整数据，未纳入达标判断；补齐食物营养信息后可自动计算。`)
    } else if (n.knownDays < n.totalDays) {
      advice.push(`${n.name}仅 ${n.knownDays}/${n.totalDays} 天数据完整，已知均值 ${n.avg}${n.unit} 仅供参考，不作达标结论。`)
    }
  })
  if (R.weights.length >= 2) {
    const wDiff = +(R.weights[R.weights.length - 1].weight - R.weights[0].weight).toFixed(1)
    const pct = Math.abs(wDiff) / Math.max(R.weights[0].weight, 0.1) * 100
    advice.push(
      wDiff < 0
        ? `记录区间内体重下降 ${Math.abs(wDiff)} kg（-${pct.toFixed(1)}%），处于健康减重区间（0.5-1kg/周）时继续保持。`
        : wDiff > 0
          ? `记录区间内体重增加 ${wDiff} kg（+${pct.toFixed(1)}%），建议关注总热量摄入与运动消耗的平衡。`
          : `记录区间内体重稳定，保持当前饮食运动节奏。`
    )
  }
  if (R.exercise.days > 0) {
    advice.push(`运动记录 ${R.exercise.days} 天累计 ${R.exercise.totalMin} min，建议下周加入 1 次力量训练提升基础代谢。`)
  }
  R.advice = advice
  loadIssues.value = issues
}

const NUTRI_ADVICE: Record<string, { over: { foods: string; text: string }; low: { foods: string; text: string } }> = {
  蛋白质: {
    over: { foods: '过量的红肉、加工肉制品、蛋白粉、过多豆制品', text: '减少高蛋白食物（红肉/蛋白粉）摄入量，适量用豆制品替代，避免加重肾脏负担' },
    low:  { foods: '瘦肉、鸡蛋、鱼虾、豆制品、低脂奶', text: '增加优质蛋白摄入，训练日每餐保证 20-30g 蛋白质' },
  },
  脂肪: {
    over: { foods: '肥肉、油炸食品、奶油、动物皮、加工零食', text: '减少肥肉/油炸/奶油制品，替换为低温烹饪的白肉与深海鱼（补充Omega-3）' },
    low:  { foods: '牛油果、坚果、深海鱼、橄榄油、亚麻籽', text: '适量补充优质脂肪，每天一小把坚果或增加鱼类摄入' },
  },
  碳水化合物: {
    over: { foods: '精制主食（白米/白面/白馒头）、甜点、含糖饮料、高GI水果', text: '减少精制主食与糖，把一半白米白面替换成全谷物（燕麦/糙米/红薯）' },
    low:  { foods: '全谷物（燕麦、糙米、藜麦）、薯类（红薯/土豆/玉米）、杂豆', text: '主食量增加全谷物与薯类，训练前后保证碳水补给，避免低血糖' },
  },
  碳水: {
    over: { foods: '精制主食（白米/白面/白馒头）、甜点、含糖饮料、高GI水果', text: '减少精制主食与糖，把一半白米白面替换成全谷物（燕麦/糙米/红薯）' },
    low:  { foods: '全谷物（燕麦、糙米、藜麦）、薯类（红薯/土豆/玉米）、杂豆', text: '主食量增加全谷物与薯类，训练前后保证碳水补给，避免低血糖' },
  },
  膳食纤维: {
    over: { foods: '短时间内过多粗杂粮（肠胃刺激）', text: '循序渐进增加粗粮，搭配温热饮水，避免一次过多刺激肠胃' },
    low:  { foods: '深色绿叶蔬菜、菌菇、全谷物、豆类、带皮水果', text: '每天保证 300-500g 蔬菜 + 200-350g 带皮水果，增加粗粮比例' },
  },
}
const DEFAULT_NUTRI_OVER = { foods: '高油高糖加工食品、精制主食', text: '减少高油高糖食物和精制主食，保持饮食均衡' }
const DEFAULT_NUTRI_LOW  = { foods: '全谷物、蔬菜、优质蛋白、水果', text: '增加食物多样性，补足全谷蔬菜与优质蛋白' }

function fmtNutrientPct(n: any, kind: 'over' | 'low') {
  if (kind === 'over') return Math.round(n.avg / n.targetMax * 100)
  return Math.round(n.avg / n.targetMin * 100)
}

onMounted(() => {
  loadAll()
  // 订阅与投递记录独立加载：即使报告数据失败，订阅状态也要能展示/操作
  loadWeeklySubscription()
  loadWeeklyDeliveries()
  loadReminders()
  // GSAP 入场
  import('gsap').then(({ gsap }) => {
    const band = bandRef.value, paper = paperRef.value
    if (!band || !paper) return
    const tl = gsap.timeline()
    tl.from(band.querySelectorAll('.star-crumbs'), { opacity: 0, y: -10, duration: 0.4, ease: 'power2.out' })
      .from(band.querySelectorAll('.db-core-wrap'), { opacity: 0, scale: 0.8, duration: 0.5, ease: 'back.out(1.4)' }, '-=0.2')
      .from(band.querySelectorAll('.db-station-wrap'), { opacity: 0, y: 20, duration: 0.4, stagger: 0.08, ease: 'power2.out' }, '-=0.3')
      .from(paper.querySelectorAll('[data-anim]'), { opacity: 0, y: 16, duration: 0.4, stagger: 0.06, ease: 'power2.out' }, '-=0.2')
  }).catch(() => {})
})
watch(reportType, () => {
  loadAll()
  // 切换时淡入
  if (paperRef.value) {
    import('gsap').then(({ gsap }) => {
      gsap.fromTo(paperRef.value!, { opacity: 0.4, y: 8 }, { opacity: 1, y: 0, duration: 0.5, ease: 'power3.out' })
    }).catch(() => {})
  }
})

/* -------------------- 视图计算 -------------------- */
const weekHeatCells = computed(() => {
  const today = new Date()
  const arr: { date: string; checked: boolean }[] = []
  // 最近 7 天（与 fetchReport 的 dates 一致），原实现多减了 dow 导致日期前移一周
  // 与 checkinSet 几乎不重叠，打卡格子显示 1 天/0 天
  for (let i = 6; i >= 0; i--) {
    const d = new Date(today); d.setDate(today.getDate() - i)
    const ds = fmtDate(d)
    arr.push({ date: ds, checked: R.checkinSet.has(ds) })
  }
  return arr
})
const monthHeatCells = computed(() => {
  const today = new Date()
  const y = today.getFullYear(), m = today.getMonth()
  const daysInMonth = new Date(y, m + 1, 0).getDate()
  const firstDow = (new Date(y, m, 1).getDay() + 6) % 7
  const cells: any[] = []
  for (let i = 0; i < firstDow; i++) cells.push({ day: '', placeholder: true, checked: false })
  for (let d = 1; d <= daysInMonth; d++) {
    const ds = `${y}-${String(m + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`
    cells.push({ day: d, placeholder: false, checked: R.checkinSet.has(ds) })
  }
  while (cells.length < 35) cells.push({ day: '', placeholder: true, checked: false })
  return cells
})

const wCmp = computed(() => {
  const ws = R.weights.map(w => w.weight)
  if (ws.length === 0) return { max: '--', min: '--', diff: 0, avg: '--' }
  const max = Math.max(...ws), min = Math.min(...ws)
  const diff = +(ws[ws.length - 1] - ws[0]).toFixed(1)
  let fluct = 0
  for (let i = 1; i < ws.length; i++) fluct += Math.abs(ws[i] - ws[i - 1])
  const avg = +(fluct / Math.max(1, ws.length - 1)).toFixed(2)
  return { max, min, diff, avg }
})

const exCmp = computed(() => {
  const days = R.exercise.days
  return {
    days,
    totalMin: R.exercise.totalMin,
    avgMin: days > 0 ? Math.round(R.exercise.totalMin / days) : 0,
    totalKcal: R.exercise.totalKcal,
    avgKcal: days > 0 ? Math.round(R.exercise.totalKcal / days) : 0,
  }
})

/* 体重趋势 SVG — 光河星轨风格 */
/** 趋势图的文字替代：图表本身不可读，读屏用户靠这句话拿到同样的结论 */
const weightChartAlt = computed(() => {
  if (R.weights.length === 0) return '体重趋势图：暂无体重记录'
  const c = wCmp.value
  const sign = c.diff > 0 ? '上升' : c.diff < 0 ? '下降' : '持平'
  const pred = R.weightPred.length > 0 ? `，另含 ${R.weightPred.length} 个预测点` : ''
  return `体重趋势图：共 ${R.weights.length} 条记录，最高 ${c.max} 千克，最低 ${c.min} 千克，期间${sign} ${Math.abs(c.diff)} 千克${pred}`
})
const weightChartSvg = computed(() => {
  const allW = [...R.weights.map(w => w.weight), ...R.weightPred.map(w => w.weight)]
  if (allW.length === 0) return '<div class="chart-empty">暂无体重记录</div>'
  const minW = Math.min(...allW) - 0.5
  const maxW = Math.max(...allW) + 0.5
  const range = Math.max(1, maxW - minW)
  const W = 640, H = 240, pad = { l: 36, r: 20, t: 20, b: 28 }
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b
  const all = [...R.weights.map(w => ({ ...w })), ...R.weightPred.map(w => ({ ...w, pred: true }))]
  const n = all.length
  const pts = all.map((a, i) => ({
    x: pad.l + (n > 1 ? i * iw / (n - 1) : iw / 2),
    y: pad.t + ih - ((a.weight - minW) / range) * ih,
    v: a.weight.toFixed(1),
    pred: (a as any).pred
  }))
  // 平滑路径
  const histPts = pts.filter(p => !p.pred)
  const predPts = pts.filter(p => p.pred)
  function smoothPath(points: typeof pts): string {
    if (points.length < 2) return points.length ? `M ${points[0].x} ${points[0].y}` : ''
    let d = `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`
    for (let i = 1; i < points.length; i++) {
      const p0 = points[i - 1], p1 = points[i]
      const cx = (p0.x + p1.x) / 2
      d += ` C ${cx.toFixed(1)} ${p0.y.toFixed(1)}, ${cx.toFixed(1)} ${p1.y.toFixed(1)}, ${p1.x.toFixed(1)} ${p1.y.toFixed(1)}`
    }
    return d
  }
  const histPath = smoothPath(histPts)
  const areaPath = histPts.length ? histPath + ` L ${histPts[histPts.length - 1].x.toFixed(1)} ${pad.t + ih} L ${histPts[0].x.toFixed(1)} ${pad.t + ih} Z` : ''
  const predPath = predPts.length ? smoothPath([histPts[histPts.length - 1], ...predPts].filter(Boolean)) : ''
  let svg = `<svg viewBox="0 0 ${W} ${H}">`
  svg += `<defs><linearGradient id="p6g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#D9A24A" stop-opacity=".22"/><stop offset="1" stop-color="#D9A24A" stop-opacity="0"/></linearGradient>`
  svg += `<filter id="p6glow"><feGaussianBlur stdDeviation="2.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>`
  if (areaPath) svg += `<path d="${areaPath}" fill="url(#p6g)"/>`
  if (histPath) svg += `<path d="${histPath}" fill="none" stroke="#D9A24A" stroke-width="2" stroke-linejoin="round" filter="url(#p6glow)"/>`
  if (predPath) svg += `<path d="${predPath}" fill="none" stroke="#E07A3F" stroke-width="2" stroke-dasharray="4 3" stroke-linejoin="round"/>`
  pts.forEach((p, i) => {
    if (p.pred) {
      svg += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4" fill="#FFF4E8" stroke="#E07A3F" stroke-width="2"/>`
    } else {
      svg += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4" fill="#fff" stroke="#B8863B" stroke-width="2"/>`
      if (i === histPts.length - 1) {
        svg += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="8" fill="none" stroke="#D9A24A" stroke-width="1" opacity=".4"><animate attributeName="r" values="6;12;6" dur="2s" repeatCount="indefinite"/><animate attributeName="opacity" values=".5;0;.5" dur="2s" repeatCount="indefinite"/></circle>`
      }
      svg += `<text x="${p.x.toFixed(1)}" y="${(p.y - 10).toFixed(1)}" text-anchor="middle" font-size="9" fill="#2A2620" font-family="Noto Serif SC">${p.v}</text>`
    }
  })
  svg += `</svg>`
  return svg
})

const bmrData = computed(() => {
  const avg = R.calories
  const bmr = R.bmr
  const knownDays = R.coverage.calorieKnownDays
  const ratio = bmr > 0 && avg > 0 ? Math.round(avg / bmr * 100) : 0
  let statusClass = 'ok', statusText = '摄入均衡'
  if (!bmr || !knownDays) { statusClass = 'none'; statusText = '数据不足' }
  else if (!R.coverage.fullWindow) {
    // 覆盖不满整周时只陈述"有记录日均"，不判整周偏高/偏低
    statusClass = 'none'
    statusText = `已记录 ${knownDays} 天`
  }
  else if (ratio > 110) { statusClass = 'over'; statusText = '摄入偏高' }
  else if (ratio < 90) { statusClass = 'low'; statusText = '摄入偏低' }
  return {
    avgKcal: knownDays ? avg : '—',
    bmr,
    ratio,
    ratioText: knownDays && bmr ? `${ratio}%` : '—',
    basisDays: knownDays,
    statusClass,
    statusText,
  }
})
const bmrStatusStyle = computed(() => {
  const c = bmrData.value.statusClass
  const colors: Record<string, string> = { ok: '#2F7D5B', over: '#C9792F', low: '#4A90B8', none: '#8A958C' }
  const bgs: Record<string, string> = { ok: 'rgba(47,125,91,.12)', over: 'rgba(201,121,47,.1)', low: 'rgba(74,144,184,.1)', none: 'rgba(138,149,156,.1)' }
  return { color: colors[c], background: bgs[c] }
})

const nutriList = computed(() => R.nutrients.map(n => {
  const target = Math.round((n.targetMin + n.targetMax) / 2)
  const known = n.avg != null && n.avg > 0
  const pct = known ? Math.round((n.avg as number) / target * 100) : 0
  const canConclude = R.coverage.recordedDays >= 3
  let level: 'over' | 'low' | 'ok' | 'none' | 'unknown' = 'ok', statusText = `达标 ${pct}%`
  const partial = n.totalDays > 0 && n.knownDays < n.totalDays
  if (!known) { level = 'none'; statusText = '未记录' }
  else if (!canConclude) {
    level = 'unknown'
    statusText = `数据不足（仅 ${R.coverage.recordedDays} 天记录）`
  } else if (partial) { level = 'unknown'; statusText = `数据不足 ${n.knownDays}/${n.totalDays}天有数据` }
  else if (!R.coverage.fullWindow) {
    level = 'unknown'
    statusText = `已记录 ${R.coverage.recordedDays} 天 · ${pct}%`
  } else if ((n.avg as number) / n.targetMax > 1.05) { level = 'over'; statusText = `超标 ${Math.round((n.avg as number) / n.targetMax * 100)}%` }
  else if ((n.avg as number) / n.targetMin < 0.85) { level = 'low'; statusText = `偏低 ${pct}%` }
  return { ...n, target, pct, level, statusText, avgText: n.avg == null ? '—' : String(n.avg) }
}))

const donutCirc = (2 * Math.PI * 22).toFixed(1)
function donutOffset(pct: number) { return (2 * Math.PI * 22 * (1 - Math.min(pct, 100) / 100)).toFixed(1) }
function donutColor(level: string) {
  return level === 'ok' ? '#3B8A5E' : level === 'over' ? '#C0522F' : level === 'low' ? '#E0A84F' : level === 'unknown' ? '#B8863B' : '#D9D4C8'
}

const articleRec = computed(() => R.articleRec)

const goalData = computed(() => {
  const start = R.startWeight || Number(userInfo.value.weight) || 0
  const current = R.weights.length ? R.weights[R.weights.length - 1].weight : Number(userInfo.value.weight) || 0
  const target = R.targetWeight || 0
  const totalSpan = start - target
  const lost = Math.max(0, +(start - current).toFixed(1))
  const left = target > 0 ? Math.max(0, +(current - target).toFixed(1)) : 0
  const progressPct = target > 0 && totalSpan > 0 ? Math.max(0, Math.min(100, Math.round(lost / totalSpan * 100))) : 0
  return { start, current: +current.toFixed(1), target, lost, left, progressPct }
})

const vsData = computed(() => {
  const curCheckin = R.coverage.recordedDays
  const prevCheckin = R.prevCheckin
  // 两期覆盖都满整窗、热量都有完整数据时才比较日均，避免拿 2 天比 7 天。
  const calComparable = R.coverage.fullWindow &&
    R.coverage.prevRecordedDays === R.coverage.windowDays &&
    R.coverage.calorieKnownDays > 0 && R.prevCalories > 0
  return {
    checkin: { cur: curCheckin, prev: prevCheckin, diff: curCheckin - prevCheckin },
    cal: {
      cur: R.calories,
      prev: R.prevCalories,
      diff: R.calories - R.prevCalories,
      comparable: calComparable,
      curText: calComparable ? `${R.calories} kcal` : '—',
      diffText: calComparable ? `${R.calories - R.prevCalories >= 0 ? '+' : ''}${R.calories - R.prevCalories} kcal` : '覆盖不足，不比较',
    },
    ex: { cur: R.exercise.totalMin, prev: R.exercise.prevMin, diff: R.exercise.totalMin - R.exercise.prevMin },
  }
})

const adviceList = computed(() => {
  const list: { icon: any; color: string; text: string }[] = []
  const defaultColors = ['#3B8A5E', '#C9792F', '#E07A3F', '#3B8A5E', '#4A90B8']
  const defaultIcons = [CheckCircle, AlertTriangle, AlertTriangle, TrendingDown, Dumbbell]
  R.advice.forEach((t, i) => {
    const icon = defaultIcons[i] || Info
    const color = defaultColors[i] || '#3B8A5E'
    list.push({ icon, color, text: t })
  })
  return list
})

/* 操作 */
function switchTab(t: 'weekly' | 'monthly') { reportType.value = t }
function go(url: string) { router.push(url) }
function saveReport() {
  // 直接导出当前报告数据快照（JSON），供离线保存/分享
  const snapshot = {
    type: reportType.value,
    generatedAt: localDateString(),
    user: userInfo.value,
    report: JSON.parse(JSON.stringify(R)),
  }
  const blob = new Blob([JSON.stringify(snapshot, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `健康报告_${reportType.value}_${localDateString()}.json`
  a.click()
  URL.revokeObjectURL(url)
}
function doPrint() { window.print() }

/* ---- 周报订阅（docs/213）：状态落库，暂停/取消重启后仍生效 ---- */
const WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
interface WeeklySub {
  user_id?: string
  subscribed: boolean
  status: string
  enabled: boolean
  weekday: number
  hour: number
  channel: string
  timezone: string
  last_sent_week: string | null
}
interface ChannelOption { channel: string; label: string; connected: boolean; notice: string }
const sub = ref<WeeklySub>({
  subscribed: false, status: 'not_subscribed', enabled: false,
  weekday: 1, hour: 9, channel: 'in_app', timezone: 'Asia/Shanghai', last_sent_week: null,
})
const subForm = reactive({ weekday: 1, hour: 9, channel: 'in_app' })
const subChannels = ref<ChannelOption[]>([
  { channel: 'in_app', label: '站内消息', connected: true, notice: '' },
])
const subBusy = ref(false)
interface WeeklyDelivery {
  iso_week: string
  channel: string
  status: string
  reason?: string
  report?: {
    period?: { since: string; until: string }
    summary?: string
    highlights?: string[]
    suggestions?: string[]
  }
}
const recentDeliveries = ref<WeeklyDelivery[]>([])
onScopeDispose(onIdentityChange(() => { recentDeliveries.value = [] }))
const subStatusText = computed(() => {
  const map: Record<string, string> = {
    active: '生效中', paused: '已暂停', cancelled: '已取消', not_subscribed: '未订阅',
  }
  return map[sub.value.status] || sub.value.status
})
const subChannelConnected = computed(() =>
  subChannels.value.find(c => c.channel === subForm.channel)?.connected !== false)
const scopeClass = computed(() => {
  if (R.coverage.recordedDays === 0) return 'insufficient'
  if (R.coverage.recordedDays < 3 || R.coverage.calorieKnownDays < 3) return 'insufficient'
  return R.coverage.fullWindow ? 'ok' : 'partial'
})
function deliveryStatusText(s: string): string {
  const map: Record<string, string> = {
    delivered: '已送达', not_connected: '未接通真实渠道', failed: '发送失败', skipped: '已跳过',
  }
  return map[s] || s
}
function applySubPayload(data: any) {
  if (data?.subscription) {
    sub.value = data.subscription as WeeklySub
    subForm.weekday = sub.value.weekday || 1
    subForm.hour = sub.value.hour ?? 9
    subForm.channel = sub.value.channel || 'in_app'
  }
  if (Array.isArray(data?.channels) && data.channels.length) subChannels.value = data.channels
}
async function loadWeeklySubscription() {
  try {
    applySubPayload(await api.ai.weeklySubscription())
  } catch { /* 订阅是增益能力，失败不影响报告阅读 */ }
}
async function loadWeeklyDeliveries() {
  const generation = getIdentityGeneration()
  try {
    const data: any = await api.ai.weeklyReports(3)
    if (generation === getIdentityGeneration()) {
      recentDeliveries.value = Array.isArray(data?.deliveries) ? data.deliveries : []
    }
  } catch {
    if (generation === getIdentityGeneration()) recentDeliveries.value = []
  }
}
async function saveSub() {
  if (subBusy.value) return
  subBusy.value = true
  try {
    applySubPayload(await api.ai.updateWeeklySubscription({
      action: 'save',
      weekday: subForm.weekday,
      hour: subForm.hour,
      channel: subForm.channel,
    }))
  } catch (e: any) {
    alert('周报订阅保存失败：' + (e?.message || '未知错误'))
  } finally { subBusy.value = false }
}
async function setSubAction(action: 'pause' | 'resume' | 'cancel') {
  if (subBusy.value) return
  subBusy.value = true
  try {
    applySubPayload(await api.ai.updateWeeklySubscription({ action }))
  } catch (e: any) {
    alert('周报订阅操作失败：' + (e?.message || '未知错误'))
  } finally { subBusy.value = false }
}

/* ---- 定时提醒（personal.reminder）---- */
interface ReminderSchedule {
  reminder_id: string
  title: string
  message: string
  timezone: string
  hour: number
  minute: number
  repeat: string
  start_date: string
  channel: string
  status: string
  quiet_start_hour: number | null
  quiet_end_hour: number | null
  last_skip_reason?: string | null
}
interface ReminderOccurrence {
  id: number
  occurrence_key: string
  scheduled_local_at?: string | null
  channel: string
  status: string
  reason?: string | null
}
interface ReminderItem {
  schedule: ReminderSchedule
  occurrences: ReminderOccurrence[]
  next_due_local?: string | null
  channel_connected: boolean
  channel_notice?: string
}
const reminders = ref<ReminderItem[]>([])
const reminderEnabled = ref(false)
const reminderChannels = ref<ChannelOption[]>([
  { channel: 'in_app', label: '站内消息', connected: true, notice: '' },
])
const reminderBusy = ref(false)
const reminderForm = reactive({
  title: '',
  message: '',
  start_date: localDateString(),
  time: '09:00',
  repeat: 'once',
  timezone: 'Asia/Shanghai',
  channel: 'in_app',
  quiet_start_hour: null as number | null,
  quiet_end_hour: 8 as number | null,
})
onScopeDispose(onIdentityChange(() => { reminders.value = [] }))
watch(() => reminderForm.quiet_start_hour, (value) => {
  if (value === null) reminderForm.quiet_end_hour = null
  else if (reminderForm.quiet_end_hour === null) reminderForm.quiet_end_hour = (value + 8) % 24
})
const reminderChannelConnected = computed(() =>
  reminderChannels.value.find(c => c.channel === reminderForm.channel)?.connected !== false)
function reminderScheduleStatus(status: string): string {
  const map: Record<string, string> = {
    active: '生效中', completed: '已完成', cancelled: '已取消',
  }
  return map[status] || status
}
function reminderResultText(status: string): string {
  const map: Record<string, string> = {
    delivered: '已触发（站内）',
    not_connected: '未接通（未发送）',
    skipped: '已跳过',
    missed: '已错过',
    dead_letter: '重试耗尽（死信）',
    failed: '触发失败',
  }
  return map[status] || status
}
function reminderReasonText(reason: string): string {
  if (!reason) return ''
  const map: Record<string, string> = {
    quiet_hours: '落在静默时段，整次跳过',
    missed_window: '已过迟到窗口，不补发',
    timezone_unavailable: '时区不可用，已跳过（未回退服务器时间）',
    before_schedule: '尚未到点',
    status_changed: '操作前提醒已被取消或完成',
    channel_email_not_connected: '邮件渠道未接通',
    channel_sms_not_connected: '短信渠道未接通',
    channel_push_not_connected: '推送渠道未接通',
  }
  if (map[reason]) return map[reason]
  if (reason.startsWith('channel_network_error')) return '渠道网络失败，按退避重试：' + reason
  if (reason.startsWith('channel_rejected')) return '渠道拒绝，未重试：' + reason
  if (reason.startsWith('max_attempts_exhausted')) return '重试次数耗尽，转死信并占住该时点：' + reason
  return reason
}
function reminderChannelLabel(channel: string): string {
  return reminderChannels.value.find(c => c.channel === channel)?.label || channel
}
function reminderRepeatText(schedule: ReminderSchedule): string {
  const hh = String(schedule.hour ?? 0).padStart(2, '0')
  const mm = String(schedule.minute ?? 0).padStart(2, '0')
  return `${schedule.repeat === 'daily' ? '每天' : '仅一次'} ${hh}:${mm} · ${schedule.start_date}`
}
function formatReminderTime(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', { hour12: false })
}
function applyReminderPayload(data: any) {
  reminderEnabled.value = !!data?.enabled
  reminders.value = Array.isArray(data?.reminders) ? data.reminders : []
  if (Array.isArray(data?.channels) && data.channels.length) reminderChannels.value = data.channels
}
async function loadReminders() {
  const generation = getIdentityGeneration()
  try {
    const data: any = await api.ai.reminders()
    if (generation === getIdentityGeneration()) applyReminderPayload(data)
  } catch {
    if (generation === getIdentityGeneration()) {
      reminders.value = []
      reminderEnabled.value = false
    }
  }
}
async function saveReminder() {
  if (reminderBusy.value) return
  const title = reminderForm.title.trim()
  const message = reminderForm.message.trim()
  if (!title || !message) { alert('请填写提醒标题和内容'); return }
  const match = /^(\d{1,2}):(\d{2})$/.exec(reminderForm.time)
  if (!match) { alert('时间格式应为 HH:MM'); return }
  const hour = Number(match[1])
  const minute = Number(match[2])
  if (hour > 23 || minute > 59) { alert('时间超出范围'); return }
  if (reminderForm.quiet_start_hour !== null && reminderForm.quiet_end_hour === null) {
    alert('静默时段需要同时填写起止小时')
    return
  }
  reminderBusy.value = true
  try {
    await api.ai.updateReminder({
      action: 'save',
      title,
      message,
      timezone: reminderForm.timezone,
      hour,
      minute,
      repeat: reminderForm.repeat as 'once' | 'daily',
      start_date: reminderForm.start_date,
      channel: reminderForm.channel,
      quiet_start_hour: reminderForm.quiet_start_hour,
      quiet_end_hour: reminderForm.quiet_start_hour === null ? null : reminderForm.quiet_end_hour,
    })
    reminderForm.title = ''
    reminderForm.message = ''
    await loadReminders()
  } catch (e: any) {
    // 403（如 FEATURE_DISABLED）不再清登录态，页面也还在：提示里要给服务端原话，
    // 不能只显示 axios 的 "Request failed with status code 403"（docs/352）
    alert('提醒创建失败：' + errorText(e))
  } finally { reminderBusy.value = false }
}
async function reminderAction(action: 'cancel' | 'complete', item: ReminderItem) {
  if (reminderBusy.value) return
  reminderBusy.value = true
  try {
    await api.ai.updateReminder({ action, reminder_id: item.schedule.reminder_id })
    await loadReminders()
  } catch (e: any) {
    const msg = errorText(e)
    alert(msg.includes('提醒不存在') ? '提醒不存在或无权操作' : '提醒操作失败：' + msg)
  } finally { reminderBusy.value = false }
}

/* ---- AI 分析 ---- */
const aiPreparing = ref(false)
const AI_CONTEXT_KEY = 'AI_CONSULT_PENDING_PROMPT'

function buildIssueList(): { name: string; kind: 'over' | 'low'; pct: number }[] {
  // 少于 3 天记录时不给 AI "超标/不足"的问题清单，避免它写成整周结论。
  if (R.coverage.recordedDays < 3) return []
  return R.nutrients
    .map(n => {
      // 缺口数据不参与"超标/偏低"结论，避免把缺失当成 0
      if (n.avg == null || n.knownDays < n.totalDays) return null
      if (n.avg / n.targetMax > 1.05) return { name: n.name, kind: 'over' as const, pct: Math.round(n.avg / n.targetMax * 100) }
      if (n.avg / n.targetMin < 0.85) return { name: n.name, kind: 'low' as const, pct: Math.round(n.avg / n.targetMin * 100) }
      return null
    })
    .filter((x): x is { name: string; kind: 'over' | 'low'; pct: number } => x !== null)
}

async function retrieveKnowledgeForIssues(issues: { name: string; kind: 'over' | 'low' }[]): Promise<string> {
  if (!issues.length) return ''
  const kb: string[] = []
  const maxQueries = Math.min(3, issues.length)
  for (let i = 0; i < maxQueries; i++) {
    const q = issues[i]
    const action = q.kind === 'over' ? '摄入超标 健康风险 控制建议' : '摄入不足 补充建议'
    try {
      const res: any = await api.ai.knowledgeRetrieve({ query: `${q.name}${action}`, top_k: 3, target_crowd: crowdTypeText.value })
      const results: any[] = res?.results || []
      results.slice(0, 2).forEach(r => {
        const content = String(r?.content || '').trim()
        if (content) kb.push(`【${q.name}${q.kind === 'over' ? '超标' : '不足'} · 知识卡片】${content.slice(0, 500)}`)
      })
    } catch { /* skip */ }
  }
  return kb.join('\n')
}

function buildReportContext(issues: { name: string; kind: 'over' | 'low'; pct: number }[], kbText: string) {
  const basePeriodLabel = reportType.value === 'weekly' ? '本周' : '本月'
  const periodDays = reportType.value === 'weekly' ? 7 : 30
  const periodLabel = R.coverage.fullWindow
    ? basePeriodLabel
    : `已记录的 ${R.coverage.recordedDays} 天`
  const nList = R.nutrients.map(n => {
    if (n.avg == null || n.knownDays === 0) {
      return `- ${n.name}：数据不足，未做达标判断`
    }
    if (n.knownDays < n.totalDays) {
      return `- ${n.name}：仅 ${n.knownDays}/${n.totalDays} 天完整，已知均值 ${n.avg}${n.unit}，不作达标判断；目标区间 ${n.targetMin}-${n.targetMax}${n.unit}`
    }
    return `- ${n.name}：实际 ${n.avg}${n.unit}，目标区间 ${n.targetMin}-${n.targetMax}${n.unit}`
  }).join('\n')
  const wStr = R.weights.length >= 2
    ? `最高 ${Math.max(...R.weights.map(w => w.weight)).toFixed(1)}kg，最低 ${Math.min(...R.weights.map(w => w.weight)).toFixed(1)}kg，较期初变化 ${(R.weights[R.weights.length - 1].weight - R.weights[0].weight).toFixed(1)}kg（记录 ${R.weights.length} 次）`
    : `共 ${R.weights.length} 次记录，数据不足无法比较`
  const weightDates = R.weights.length ? R.weights.map((w: any) => `${w.date || '??'} ${w.weight.toFixed(1)}kg`).join('、') : '无'
  const report_body =
`【基本信息】
- 身高/体重/BMI：${userInfo.value.height || '--'} cm / ${userInfo.value.weight || '--'} kg / ${bmi.value || '--'}
- BMR（静息代谢）：${R.bmr} kcal
- 人群标签：${crowdTypeText.value}
- 目标体重：${R.targetWeight} kg

【记录覆盖范围】${R.coverage.statement}
- 有饮食记录：${R.coverage.recordedDays}/${R.coverage.windowDays || periodDays} 天
- 未记录日：${R.coverage.unrecordedDates.length ? R.coverage.unrecordedDates.join('、') : '无'}
- 热量数据完整：${R.coverage.calorieKnownDays} 天
- 规则：未记录日不插值、不补 0，结论只覆盖已记录日；数据不足时不下整周高低结论。

【${periodLabel}体重】${wStr}
- 详细记录：${weightDates}

【${periodLabel}运动】${R.exercise.days} 天，总时长 ${R.exercise.totalMin} 分钟，总消耗 ${R.exercise.totalKcal} kcal（上一周期 ${R.exercise.prevMin} 分钟）

【${periodLabel}饮食】有记录日均热量 ${R.coverage.calorieKnownDays ? R.calories : '数据不足'} kcal（基于 ${R.coverage.calorieKnownDays} 天完整热量数据；上一周期 ${R.prevCalories || '数据不足'} kcal）
各营养素（只列可判断项）：
${nList}`

  const issueRows = issues.length
    ? issues.map(i => {
        const cfg = (i.kind === 'over' ? NUTRI_ADVICE[i.name]?.over : NUTRI_ADVICE[i.name]?.low) ?? (i.kind === 'over' ? DEFAULT_NUTRI_OVER : DEFAULT_NUTRI_LOW)
        const n = R.nutrients.find((x: any) => x.name === i.name)
        const actualTarget = n ? `${n.avg}${n.unit} / ${n.targetMin}-${n.targetMax}${n.unit}` : '--'
        const status = i.kind === 'over' ? `超标约 ${i.pct}%` : `仅约 ${i.pct}%，不足`
        return `| ${i.name} | ${status} | ${actualTarget} | ${cfg.foods} |`
      }).join('\n')
    : '|（暂无明显营养超标/不足问题）| - | - | - |'
  const issue_table = `| 营养素 | 状态 | 实际值 / 目标区间 | 必须针对的食物类别 |\n|---|---|---|---|\n${issueRows}`
  return { period_label: periodLabel, report_body, issue_table, kb_snippets: kbText || '（无本地知识库参考）' }
}

async function askAI() {
  if (aiPreparing.value) return
  aiPreparing.value = true
  try {
    const issues = buildIssueList()
    const kbText = await retrieveKnowledgeForIssues(issues)
    const periodLabel = reportType.value === 'weekly' ? '本周' : '本月'
    const displayText = `请帮我分析一下${periodLabel}的健康数据`
    sessionStorage.setItem(AI_CONTEXT_KEY, JSON.stringify({
      displayText,
      prompt: displayText,
      actualQuestion: displayText,
      report_context: buildReportContext(issues, kbText),
      high_performance: userStore.highPerformance,
      source: 'health-report',
      period: reportType.value,
      createdAt: Date.now(),
    }))
    aiPreparing.value = false
    router.push('/dashboard/ai-consult')
  } catch (e: any) {
    alert('AI 分析准备失败：' + (e?.message || '未知错误，请稍后重试'))
    aiPreparing.value = false
  }
}
</script>

<style scoped>
.diet-page { font-family: 'Noto Sans SC', system-ui, sans-serif; --txt: #2A2620; }

/* ===== 深壳星轨带 ===== */
.db-band {
  background: linear-gradient(180deg, #1A140C 0%, #2A2018 60%, #1A140C 100%);
  border-radius: 18px; padding: 20px 28px 16px; position: relative; overflow: hidden;
  margin-bottom: 16px;
}
.db-glow { position: absolute; border-radius: 50%; filter: blur(60px); pointer-events: none; }
.db-glow--1 { width: 280px; height: 280px; background: rgba(217,162,74,.1); top: -80px; right: 10%; }
.db-glow--2 { width: 200px; height: 200px; background: rgba(184,134,59,.08); bottom: -60px; left: 5%; }
.db-top { display: flex; align-items: center; margin-bottom: 8px; }
.star-crumbs { display: flex; align-items: center; gap: 0; }
.crumb-wrap { display: inline-flex; align-items: center; }
.crumb-link { width: 24px; height: 1px; background: rgba(217,162,74,.3); margin: 0 4px; }
.crumb-node {
  display: inline-flex; align-items: center; gap: 5px; font-size: 11px; color: rgba(255,255,255,.5);
  background: none; border: none; cursor: pointer; font-family: inherit; transition: color .25s;
}
.crumb-node:hover { color: rgba(255,255,255,.8); }
.crumb-node.hot { color: #D9A24A; }
.crumb-node .nd {
  width: 18px; height: 18px; border-radius: 6px; background: rgba(217,162,74,.12);
  display: flex; align-items: center; justify-content: center; color: #D9A24A;
}
.crumb-node.hot .nd { background: rgba(217,162,74,.25); }
.db-top-right { margin-left: auto; display: flex; align-items: center; gap: 12px; }
.db-date { font-size: 11px; color: rgba(255,255,255,.6); display: flex; align-items: center; gap: 4px; }
.db-date b { color: #D9A24A; font-family: 'Noto Serif SC', serif; }

.db-const { position: relative; min-height: 90px; display: flex; align-items: center; justify-content: center; }
.db-line { position: absolute; inset: 0; width: 100%; height: 100%; opacity: .25; }
.db-line path { fill: none; stroke: #D9A24A; stroke-width: 1.5; stroke-dasharray: 4 6; }
.db-core-wrap { position: relative; z-index: 2; }
.db-core {
  display: flex; align-items: center; gap: 10px; padding: 8px 16px;
  background: rgba(26,20,12,.6); border: 1px solid rgba(217,162,74,.3); border-radius: 14px;
  backdrop-filter: blur(8px);
}
.db-core .star {
  width: 34px; height: 34px; border-radius: 10px; display: flex; align-items: center; justify-content: center;
  background: radial-gradient(circle at 34% 30%, #3A2E1B, #1A140C 72%); color: #D9A24A;
  border: 1px solid rgba(217,162,74,.4);
}
.db-core .tt { display: flex; flex-direction: column; }
.db-core .tt b { font-size: 14px; color: #fff; font-family: 'Noto Serif SC', serif; }
.db-core .tt span { font-size: 8px; color: rgba(217,162,74,.5); letter-spacing: .12em; }

.db-station-wrap { position: absolute; top: 50%; transform: translateY(-50%); z-index: 3; cursor: pointer; }
.db-station {
  display: flex; flex-direction: column; align-items: center; gap: 2px;
  width: 72px; text-align: center;
}
.db-station .wb {
  width: 36px; height: 36px; border-radius: 50%; display: flex; align-items: center; justify-content: center;
  color: #D9A24A; font-family: 'Noto Serif SC', serif;
  background: radial-gradient(circle at 34% 30%, #3A2E1B, #1A140C 72%);
  border: 2px solid rgba(217,162,74,.4); transition: .3s;
}
.db-station:hover .wb { border-color: #D9A24A; box-shadow: 0 0 12px rgba(217,162,74,.4); }
.db-station.lit .wb { border-color: #D9A24A; box-shadow: 0 0 16px rgba(217,162,74,.5); background: radial-gradient(circle at 34% 30%, #4A3A22, #1A140C 72%); }
.db-station .nm { font-size: 10px; color: rgba(255,255,255,.7); font-weight: 600; }
.db-station.lit .nm { color: #D9A24A; }
.db-station .ds { font-size: 9px; color: rgba(217,162,74,.6); }

@keyframes tpFloat { from { transform: translateY(-4px); } to { transform: translateY(4px); } }

/* ===== 浅芯工作区 ===== */
.db-paper {
  background: rgba(255,252,247,.92); border: 1px solid rgba(184,134,59,.14);
  border-radius: 18px; padding: 20px 24px;
}
.m-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; flex-wrap: wrap; gap: 8px; }
.sec-t { font-size: 14px; font-weight: 700; color: #2A2620; }
.m-pills { display: flex; gap: 6px; flex-wrap: wrap; }
.pill {
  font-size: 10px; color: #B8863B; background: rgba(184,134,59,.1);
  padding: 3px 10px; border-radius: 99px; display: flex; align-items: center; gap: 4px; font-weight: 600;
}
.pill b { color: #2A2620; font-family: 'Noto Serif SC', serif; }
.pill-btn {
  font-size: 10px; color: #B8863B; background: rgba(184,134,59,.1);
  padding: 4px 10px; border-radius: 99px; border: 1px solid rgba(184,134,59,.2);
  display: flex; align-items: center; gap: 4px; font-weight: 600; cursor: pointer; font-family: inherit; transition: .2s;
}
.pill-btn:hover { background: rgba(184,134,59,.18); border-color: #B8863B; }
.pill-btn:disabled { opacity: .5; cursor: not-allowed; }
.pill-btn.save { background: linear-gradient(135deg, rgba(217,162,74,.2), rgba(184,134,59,.14)); }

/* 三卡 */
.rpt-top { display: grid; grid-template-columns: 1.25fr 1fr 1fr; gap: 10px; margin-bottom: 12px; }
@media (max-width: 900px) { .rpt-top { grid-template-columns: 1fr; } }
.rpt-card {
  background: rgba(255,255,255,.72); border: 1px solid rgba(184,134,59,.16);
  border-radius: 14px; padding: 14px;
}
.rpt-card .rh { display: flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 700; color: #2A2620; margin-bottom: 10px; }
.rpt-card .rh svg { color: #B8863B; }
.rpt-heat { display: grid; grid-template-columns: repeat(7, 1fr); gap: 2px; }
.rpt-heat i { aspect-ratio: 1; border-radius: 3px; background: rgba(184,134,59,.1); }
.rpt-heat i.lv1 { background: linear-gradient(135deg, #D9A24A, #B8863B); }
.rpt-heat-month { display: grid; grid-template-columns: repeat(7, 1fr); gap: 2px; }
.rpt-heat-month .mc { aspect-ratio: 1; font-size: 7px; display: flex; align-items: center; justify-content: center; border-radius: 3px; background: rgba(184,134,59,.08); color: rgba(42,38,32,.3); font-weight: 600; }
.rpt-heat-month .mc.ph { background: transparent; color: transparent; }
.rpt-heat-month .mc.lv1 { background: linear-gradient(135deg, rgba(217,162,74,.3), rgba(184,134,59,.2)); color: #B8863B; }
.rpt-heat-row { display: flex; justify-content: space-between; font-size: 10px; color: rgba(42,38,32,.4); margin-top: 6px; }
.rpt-heat-row span:nth-child(2) { color: #B8863B; font-weight: 700; }

.rpt-cmp { display: flex; flex-direction: column; gap: 4px; }
.rpt-cmp .rr { display: flex; justify-content: space-between; font-size: 11.5px; padding: 3px 0; border-bottom: 1px dashed rgba(184,134,59,.1); }
.rpt-cmp .rr:last-child { border: none; }
.rpt-cmp .rr span { color: rgba(42,38,32,.5); }
.rpt-cmp .rr b { color: #2A2620; font-family: 'Noto Serif SC', serif; }
.rpt-cmp .rr b.down { color: #2F7D5B; }
.rpt-cmp .rr b.up { color: #C0522F; }

/* 区块网格 */
.m-blocks { display: grid; grid-template-columns: 7fr 5fr; gap: 10px; margin-bottom: 12px; }
@media (max-width: 900px) { .m-blocks { grid-template-columns: 1fr; } }
.m-block {
  background: rgba(255,255,255,.72); border: 1px solid rgba(184,134,59,.16);
  border-radius: 14px; padding: 14px;
}
.m-block .bl-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.m-block .bl-head b { font-size: 12.5px; color: #2A2620; font-family: 'Noto Serif SC', serif; }
.m-block .bl-head span { font-size: 10px; color: rgba(42,38,32,.4); }
.chart-box { width: 100%; }
.chart-box svg { width: 100%; height: auto; display: block; }
.chart-empty { text-align: center; padding: 40px 0; color: rgba(42,38,32,.3); font-size: 12px; }
.sec-label { font-size: 10px; color: rgba(42,38,32,.4); margin-top: 10px; font-weight: 600; }

/* 营养环形图 */
.rpt-donut-row { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
.rpt-donut { display: flex; align-items: center; gap: 8px; padding: 6px; border-radius: 10px; background: rgba(255,255,255,.5); }
.rpt-donut svg { width: 48px; height: 48px; flex-shrink: 0; }
.rpt-donut .dn { font-size: 12px; font-weight: 800; color: #2A2620; font-family: 'Noto Serif SC', serif; }
.rpt-donut .dn small { font-size: 9px; color: rgba(42,38,32,.4); font-weight: 400; }
.rpt-donut .dl { font-size: 10px; color: rgba(42,38,32,.5); }
.rpt-donut .dt { font-size: 9px; font-weight: 700; padding: 1px 6px; border-radius: 99px; }
.rpt-donut .dt.ok { color: #2F7D5B; background: rgba(47,125,91,.1); }
.rpt-donut .dt.over { color: #C0522F; background: rgba(192,82,47,.1); }
.rpt-donut .dt.low { color: #E0A84F; background: rgba(224,168,79,.1); }
.rpt-donut .dt.none { color: #8A958C; background: rgba(138,149,156,.1); }
.rpt-donut .dt.unknown { color: #8C6B2F; background: rgba(184,134,59,.12); font-size: 8.5px; }

.rpt-load-warn { display: flex; align-items: flex-start; gap: 9px; margin: 0 0 12px; padding: 10px 12px; border: 1px solid rgba(192,82,47,.22); background: rgba(192,82,47,.07); border-radius: 12px; font-size: 11px; line-height: 1.7; color: #7A4A32; }
.rpt-load-warn svg { flex-shrink: 0; margin-top: 2px; color: #C0522F; }
.rpt-load-warn div { flex: 1; display: flex; flex-direction: column; gap: 2px; }
.rpt-load-warn b { color: #A34525; }
.rpt-load-warn span { color: #7A5A45; }
.rpt-load-warn button { flex-shrink: 0; border: 1px solid rgba(192,82,47,.3); background: #fff; color: #A34525; border-radius: 99px; padding: 3px 10px; font-size: 10.5px; font-weight: 700; cursor: pointer; }
.rpt-load-warn button:disabled { opacity: .55; cursor: default; }

/* 目标进度 */
.rpt-goal-bar { height: 8px; background: rgba(184,134,59,.1); border-radius: 99px; overflow: hidden; }
.rpt-goal-fill { height: 100%; background: linear-gradient(90deg, #D9A24A, #B8863B); border-radius: 99px; transition: width .5s ease; }
.rpt-goal-ticks { display: flex; justify-content: space-between; font-size: 10px; color: rgba(42,38,32,.4); margin-top: 4px; }
.rpt-goal-ticks .cur { color: #B8863B; font-weight: 700; font-family: 'Noto Serif SC', serif; }

/* vs 上期 */
.rpt-vs { display: flex; align-items: stretch; }
.rpt-vs-cell { flex: 1; text-align: center; padding: 4px; }
.rpt-vs-cell .k { font-size: 10px; color: rgba(42,38,32,.4); }
.rpt-vs-cell .v { font-size: 14px; font-weight: 800; color: #2A2620; font-family: 'Noto Serif SC', serif; margin: 2px 0; }
.rpt-vs-cell .v small { font-size: 9px; color: rgba(42,38,32,.4); font-weight: 400; }
.rpt-vs-cell .t { font-size: 9.5px; font-weight: 600; }
.rpt-vs-cell .t.up { color: #2F7D5B; }
.rpt-vs-cell .t.down { color: #C0522F; }
.rpt-vs-cell .t.muted { color: rgba(42,38,32,.4); }
.rpt-vs-sep { width: 1px; background: rgba(184,134,59,.12); margin: 4px 0; }

/* 记录覆盖范围（docs/213）：结论只覆盖已记录日 */
.rpt-scope {
  margin: 0 0 12px; padding: 10px 13px; border-radius: 12px;
  border: 1px solid rgba(184,134,59,.2); background: rgba(184,134,59,.06);
  font-size: 11px; color: #4A4338; line-height: 1.7;
}
.rpt-scope .rs-head { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
.rpt-scope .rs-head svg { color: #B8863B; flex-shrink: 0; }
.rpt-scope .rs-head b { font-size: 11.5px; color: #2A2620; }
.rpt-scope .rs-head span { color: rgba(42,38,32,.55); }
.rpt-scope .rs-head em {
  font-style: normal; font-size: 9.5px; font-weight: 700; padding: 1px 8px;
  border-radius: 99px; background: rgba(192,82,47,.1); color: #A34525;
}
.rpt-scope p { margin: 4px 0 0; }
.rpt-scope .rs-meta { display: flex; flex-wrap: wrap; gap: 4px 14px; margin-top: 4px; font-size: 10px; color: rgba(42,38,32,.5); }
.rpt-scope.ok { border-color: rgba(47,125,91,.22); background: rgba(47,125,91,.06); }
.rpt-scope.ok .rs-head svg { color: #2F7D5B; }
.rpt-scope.partial { border-color: rgba(184,134,59,.3); }
.rpt-scope.insufficient { border-color: rgba(192,82,47,.22); background: rgba(192,82,47,.06); }
.rpt-scope.insufficient .rs-head svg { color: #C0522F; }

/* 周报订阅（docs/213）：状态落库，暂停/取消重启后仍生效 */
.rpt-sub .sub-row { display: flex; flex-wrap: wrap; gap: 10px; }
.rpt-sub .sub-row label { display: flex; align-items: center; gap: 6px; font-size: 11px; color: rgba(42,38,32,.6); }
.rpt-sub select {
  border: 1px solid rgba(184,134,59,.25); background: #fff; border-radius: 8px;
  padding: 3px 6px; font-size: 11px; color: #2A2620; font-family: inherit;
}
.rpt-sub input[type="text"],
.rpt-sub input[type="date"],
.rpt-sub input[type="time"] {
  border: 1px solid rgba(184,134,59,.25); background: #fff; border-radius: 8px;
  padding: 3px 6px; font-size: 11px; color: #2A2620; font-family: inherit;
}
.rpt-sub input:disabled { opacity: .55; }
.rpt-sub .sub-row label.grow { flex: 1 1 220px; }
.rpt-sub .sub-row label.grow input { width: 100%; }
.rpt-sub select:disabled { opacity: .55; }
.rpt-sub .sub-note { margin-top: 8px; font-size: 10.5px; color: rgba(42,38,32,.5); }
.rpt-sub .sub-note.warn { color: #A34525; }
.rpt-sub .sub-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 9px; }
.rpt-sub .sub-btn {
  border: 1px solid rgba(184,134,59,.3); background: #fff; color: #7A5A2E;
  border-radius: 99px; padding: 4px 12px; font-size: 11px; font-weight: 700;
  cursor: pointer; font-family: inherit;
}
.rpt-sub .sub-btn.primary { background: #B8863B; border-color: #B8863B; color: #fff; }
.rpt-sub .sub-btn.danger { border-color: rgba(192,82,47,.35); color: #A34525; }
.rpt-sub .sub-btn:disabled { opacity: .5; cursor: default; }
.rpt-sub .sub-deliveries {
  margin-top: 9px; padding-top: 8px; border-top: 1px dashed rgba(184,134,59,.2);
  display: flex; flex-direction: column; gap: 4px;
}
.rpt-sub .sub-delivery-row { display: flex; flex-wrap: wrap; gap: 10px; font-size: 10.5px; color: rgba(42,38,32,.55); }
.rpt-sub .sub-delivery-row b { color: #2A2620; }
.rpt-sub .sub-delivery-report { margin-top: 4px; font-size: 12px; line-height: 1.65; color: #433a2d; }
.rpt-sub .sub-delivery-report summary { cursor: pointer; font-weight: 600; }
.rpt-sub .sub-delivery-report p { margin: 6px 0; white-space: pre-line; }
.rpt-sub .sub-delivery-report ul { margin: 4px 0; padding-left: 18px; list-style: disc; }

/* 健康总结 */
.rpt-advice { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 8px; }
.rpt-advice li { display: flex; align-items: flex-start; gap: 8px; font-size: 12px; color: #2A2620; line-height: 1.6; }
.rpt-advice li svg { flex-shrink: 0; margin-top: 2px; }

/* 文章推荐 */
.rpt-article {
  display: flex; align-items: center; gap: 12px; padding: 14px;
  background: rgba(255,255,255,.72); border: 1px solid rgba(184,134,59,.16);
  border-radius: 14px; cursor: pointer; transition: .25s;
}
.rpt-article:hover { border-color: #B8863B; transform: translateY(-2px); box-shadow: 0 8px 24px -10px rgba(184,134,59,.25); }
.rpt-article .ar-ic {
  width: 36px; height: 36px; border-radius: 10px; display: flex; align-items: center; justify-content: center;
  background: rgba(184,134,59,.1); color: #B8863B; flex-shrink: 0;
}
.rpt-article .ar-tag { font-size: 9.5px; color: #B8863B; font-weight: 600; }
.rpt-article .ar-title { font-size: 13px; font-weight: 700; color: #2A2620; margin: 2px 0; }
.rpt-article .ar-desc { font-size: 11px; color: rgba(42,38,32,.5); line-height: 1.5; }
</style>
