import {useMediaQuery} from '@astryxdesign/core/hooks';
import {AppShell} from '@astryxdesign/core/AppShell';
import {Banner} from '@astryxdesign/core/Banner';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {Heading} from '@astryxdesign/core/Heading';
import {Link} from '@astryxdesign/core/Link';
import {SideNav, SideNavHeading, SideNavItem, SideNavSection} from '@astryxdesign/core/SideNav';
import {HStack, VStack} from '@astryxdesign/core/Stack';
import {StatusDot} from '@astryxdesign/core/StatusDot';
import {proportional, Table} from '@astryxdesign/core/Table';
import {Text} from '@astryxdesign/core/Text';
import {Timestamp} from '@astryxdesign/core/Timestamp';
import {useEffect, useState} from 'react';
import {capitalize, groupFailures, isRunning, ORDER, plural, type Project, type Run, type RunSummary, STATUS, usePolled} from './data';
import {ProjectDrawer} from './ProjectDrawer';

/** The address keeps the chosen run and project, so Back and reload work. */
function useHash(): string[] {
  const [hash, setHash] = useState(location.hash);
  useEffect(() => {
    const update = () => setHash(location.hash);
    addEventListener('hashchange', update);
    return () => removeEventListener('hashchange', update);
  }, []);
  return hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent);
}

function headline(run: Run) {
  const count = (s: string) => run.results.filter(r => r.status === s).length;
  const tested = run.results.length - count('skipped') - count('pinned');
  if (!tested) return isRunning(run) ? 'Testing the first projects' : 'No projects could be tested';
  return `Breaks ${count('broken')} of ${plural(tested, 'tested project')}`;
}

function whatHappened(project: Project) {
  const [group] = groupFailures(project.failures);
  if (!group) return capitalize(project.reason);
  const {blame, message} = group[0];
  return blame ? `${blame.symbol} was ${blame.kind}` : message.split('\n')[0];
}

type Row = {name: string; project?: Project; step?: string};

function Name({row, runId}: {row: Row; runId: string}) {
  if (!row.project) return <Text weight="semibold">{row.name}</Text>;
  return <Link href={`#/${runId}/${encodeURIComponent(row.name)}`} weight="semibold">{row.name}</Link>;
}

function Result({row: {project, step}}: {row: Row}) {
  const {label, dot} = project ? STATUS[project.status] : {label: step === 'testing' ? 'Testing' : 'Installing', dot: 'accent' as const};
  return (
    <HStack gap={2} align="center">
      <StatusDot variant={dot} label={label} isPulsing={!project} />
      <Text>{label}</Text>
    </HStack>
  );
}

function What({row: {project}}: {row: Row}) {
  const text = project && whatHappened(project);
  return text ? <Text color="secondary" maxLines={2}>{text}</Text> : null;
}

function RunView({run}: {run: Run}) {
  const live = isRunning(run);
  const isNarrow = useMediaQuery('(max-width: 640px)');
  const done: Row[] = [...run.results]
    .sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status) || b.downloads - a.downloads)
    .map(project => ({name: project.name, project}));
  const active: Row[] = live ? Object.entries(run.active).map(([name, step]) => ({name, step})) : [];

  return (
    <VStack gap={6} padding={6}>
      <VStack gap={2}>
        <Heading level={1} textWrap="balance">{run.package} {run.candidate}: {headline(run).toLowerCase()}</Heading>
        <Text color="secondary" display="block">
          Compared with {run.baseline} on Python {run.python}{run.as_of && `, using projects as of ${run.as_of}`}.
          {run.seconds !== undefined && ` Took ${run.seconds < 90 ? plural(Math.round(run.seconds), 'second') : plural(Math.round(run.seconds / 60), 'minute')}.`}
        </Text>
      </VStack>
      {!live && run.state !== 'finished' && (
        <Banner status="warning" title="This run stopped early" description="Only the projects that finished are shown." />
      )}
      <Table<Row>
        data={[...active, ...done]}
        idKey="name"
        hasHover
        verticalAlign="top"
        columns={isNarrow ? [
          {key: 'name', header: 'Projects', renderCell: row => (
            <VStack gap={1}><Name row={row} runId={run.id} /><Result row={row} /><What row={row} /></VStack>
          )},
        ] : [
          {key: 'name', header: 'Project', renderCell: row => <Name row={row} runId={run.id} />},
          {key: 'status', header: 'Result', renderCell: row => <Result row={row} />},
          {key: 'why', header: 'What happened', width: proportional(2), renderCell: row => <What row={row} />},
          {key: 'tests', header: 'Tests passing before', align: 'end', renderCell: ({project}) => (
            <Text hasTabularNumbers>{project?.passed ? project.passed.toLocaleString() : ''}</Text>
          )},
        ]}
      />
    </VStack>
  );
}

export function App() {
  const [chosen, projectName] = useHash();
  const list = usePolled<RunSummary[]>('/api/runs', 3000);
  const runs = list.data ?? [];
  const id = chosen || runs[0]?.id;
  const current = usePolled<Run>(id ? `/api/runs/${id}` : null, 3000);
  const project = current.data?.results.find(r => r.name === projectName);
  const error = list.error ?? current.error;

  return (
    <AppShell
      banner={error && <Banner status="error" container="section" title={error} />}
      sideNav={
        <SideNav header={<SideNavHeading heading="Ripple" />}>
          <SideNavSection title="Runs">
            {runs.map(run => {
              const broken = run.counts.broken ?? 0;
              return (
                <SideNavItem
                  key={run.id}
                  label={`${run.package} ${run.candidate}`}
                  href={`#/${run.id}`}
                  isSelected={run.id === id}
                  icon={<StatusDot
                    variant={isRunning(run) ? 'accent' : broken ? 'error' : run.counts.safe ? 'success' : 'neutral'}
                    label={isRunning(run) ? 'Running' : broken ? `Breaks ${plural(broken, 'project')}` : 'No breakage found'}
                    isPulsing={isRunning(run)}
                  />}
                  endContent={<Timestamp value={run.started} format="relative_short" hasTooltip={false} isLive />}
                />
              );
            })}
          </SideNavSection>
        </SideNav>
      }
    >
      {current.data ? (
        <RunView run={current.data} />
      ) : list.data && !runs.length ? (
        <VStack padding={10}>
          <EmptyState headingLevel={1} title="No runs yet" description="Run “ripple check” in your library’s folder. The results appear here while it works." />
        </VStack>
      ) : null}
      <ProjectDrawer project={project} onClose={() => { location.hash = `#/${id}`; }} />
    </AppShell>
  );
}
