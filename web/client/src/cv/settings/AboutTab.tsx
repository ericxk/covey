import React from 'react';
import type { SettingsAbout, SettingsAboutFeature } from '@shared/api.interface';
import { aboutGroups, codeParts, switchCommand, type AboutGroup } from '../about';

/** 一行说明，里面的开关名放等宽字（不混进标题） */
const Line: React.FC<{ text: string }> = ({ text }) => (
  <>{codeParts(text).map((p, i) => (p.code ? <code key={i} className="mono">{p.text}</code> : <React.Fragment key={i}>{p.text}</React.Fragment>))}</>
);

/** 一项功能：开着的写好处，下面一行写细节和它读的开关；没开的整行变淡，下面一行写怎么开（同卡片）。开没开不另画一列：组名上写了开着几项，开着的排在前 */
const FeatureRow: React.FC<{ f: SettingsAboutFeature }> = ({ f }) => {
  const sub: string = f.on ? [f.line, f.switch ? `开关 ${f.switch}` : ''].filter(Boolean).join(' · ') : f.line ? `没开：${f.line}` : '没开';
  return (
    <div className={`st-item ab-f${f.on ? '' : ' off'}`} data-testid="about-feature">
      <div className="st-item-t">
        <div className="st-item-l">{f.name}</div>
        <div className="st-item-d">{f.good}</div>
        {sub ? <div className="st-item-d ab-sub"><Line text={sub} /></div> : null}
      </div>
    </div>
  );
};

/**
 * 设置页「能做什么」（只读，/settings/about；飞书设置卡上点进来）：这台机器能用哪些 Harness、哪些现在用不了和原因，
 * 按组列功能（组名后写开着几项，开着的在前），扩展，最后一段写怎么改开关。about 缺了（旧 Covey）写一句还没同步，不报错。
 */
export const AboutTab: React.FC<{ about: SettingsAbout | null }> = ({ about }) => {
  if (!about) {
    return <p className="st-faint" data-testid="about-missing">这一页的内容还没同步过来：Covey 升级到带「能做什么」的版本后会推上来，飞书设置卡上照旧能看。</p>;
  }
  const groups: AboutGroup[] = aboutGroups(about);
  return (
    <div className="ab" data-testid="about">
      <section className="st-sec">
        <h3 className="st-h">这台机器{about.host ? <span className="ab-meta">{about.host}</span> : null}</h3>
        <div className="st-list st-card">
          <div className="st-item">
            <div className="st-item-t">
              <div className="st-item-l">能用的 Harness</div>
              <div className="st-item-d st-now">{about.harnesses.length ? about.harnesses.join('、') : '一个都没启用'}</div>
            </div>
          </div>
          {about.down.map(([name, why]) => (
            <div className="st-item ab-f off" key={name} data-testid="about-down">
              <div className="st-item-t">
                <div className="st-item-l">{name}</div>
                <div className="st-item-d"><Line text={`现在用不了：${why}`} /></div>
              </div>
            </div>
          ))}
        </div>
      </section>
      {groups.map((g: AboutGroup) => (
        <section className="st-sec" key={g.key || g.title} data-testid="about-group">
          <h3 className="st-h">{g.title}<span className="ab-meta">开着 {g.on}/{g.total}</span></h3>
          <div className="st-list st-card">{g.features.map((f: SettingsAboutFeature) => <FeatureRow key={f.name} f={f} />)}</div>
        </section>
      ))}
      <section className="st-sec">
        <h3 className="st-h">扩展</h3>
        <div className="st-list st-card">
          <div className="st-item">
            <div className="st-item-t">
              <div className="st-item-d st-now">{about.extensions.length ? about.extensions.join('、') : '没有启用扩展'}</div>
            </div>
          </div>
        </div>
      </section>
      <section className="st-sec">
        <p className="st-note">这一页只读。开关写在服务清单里，改一个：在服务正在运行的代码目录里跑下面这条，先带着 --dry-run 看会改什么，没问题再去掉它跑一次，刷新这一页看；想一次打开演示用的一组，把“开关=值”换成 --preset showcase。</p>
        <pre className="ab-cmd mono" data-testid="about-cmd">{switchCommand(about)}</pre>
      </section>
    </div>
  );
};
