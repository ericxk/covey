import React from 'react';
import { Link } from 'react-router-dom';
import type { SettingsAbout, SettingsAboutFeature } from '@shared/api.interface';
import { aboutGroups, codeParts, type AboutGroup } from '../about';
import { PLUGINS_TO } from '../plugins';

/** 一行说明，里面的环境变量/参数名放等宽字（不混进标题） */
const Line: React.FC<{ text: string }> = ({ text }) => (
  <>{codeParts(text).map((p, i) => (p.code ? <code key={i} className="mono">{p.text}</code> : <React.Fragment key={i}>{p.text}</React.Fragment>))}</>
);

/** 一项功能：开着的写好处和细节；没开的整行变淡，下面一行写原因或开启入口（同卡片）。开没开不另画一列：组名上写了开着几项，开着的排在前 */
const FeatureRow: React.FC<{ f: SettingsAboutFeature }> = ({ f }) => {
  const sub: string = f.on ? f.line : f.line ? `没开：${f.line}` : '没开';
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
 * 设置页「能做什么」（只读，/settings/about）：这台机器能用哪些 Harness、哪些现在用不了和原因，
 * 按组列功能（组名后写开着几项，开着的在前），扩展，最后一段写怎么改开关。about 缺了（旧 Covey）写一句还没同步，不报错。
 */
export const AboutTab: React.FC<{ about: SettingsAbout | null; embedded?: boolean }> = ({ about, embedded }) => {
  if (!about) {
    return <p className="st-faint" data-testid="about-missing">这一页还没同步过来，稍后刷新，或升级 Covey 后就能在这里看。</p>;
  }
  const groups: AboutGroup[] = aboutGroups(about);
  return (
    <div className={embedded ? 'ab ab-embed' : 'ab'} data-testid="about">
      <section className="st-sec">
        <h3 className="st-h">这台机器{about.host ? <span className="ab-meta">{about.host}</span> : null}</h3>
        <div className="st-list st-card">
          <div className="st-item">
            <div className="st-item-t">
              <div className="st-item-l">可用运行环境</div>
              <div className="st-item-d st-now">{about.harnesses.length ? about.harnesses.join('、') : '一个都没启用'}</div>
            </div>
          </div>
          {about.hosting ? (
            <div className="st-item" data-testid="about-hosting">
              <div className="st-item-t">
                <div className="st-item-l">运行环境托管</div>
                <div className="st-item-d st-now">{about.hosting.summary}</div>
                {about.hosting.next ? <div className="st-item-d ab-sub"><Line text={about.hosting.next} /></div> : null}
              </div>
            </div>
          ) : null}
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
            <Link className="st-link" to={PLUGINS_TO}>管理插件</Link>
          </div>
        </div>
      </section>
      <section className="st-sec">
        <p className="st-note">这里只看当前机器开了哪些功能；提醒和自动更新在「通用」里改，代答在「代答」里改。</p>
      </section>
    </div>
  );
};
