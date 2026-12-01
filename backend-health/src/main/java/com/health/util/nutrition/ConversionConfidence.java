package com.health.util.nutrition;

/**
 * 份量换算的可信度。
 *
 * <p>刻意只有三档：能参与计算的只有前两档，{@link #UNRESOLVED} 表示
 * 「换算不出来」，此时不得退化成 0 或某个默认克重。</p>
 */
public enum ConversionConfidence {

    /** 数值直接以克给出（来自数据库记录），无需换算。 */
    EXACT,

    /** 经过有出处的估算（密度表、份量表、单件重量），必须同时给出假设码。 */
    APPROXIMATE,

    /** 缺必要信息，换算不出来；不得编造克重。 */
    UNRESOLVED
}
