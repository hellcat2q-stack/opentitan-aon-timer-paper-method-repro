"""Local NOVA corrections; frozen751 parents and4507 identities stay unchanged."""
import math
import numpy as np
from nova_policy import NovaSelector, Parameters
from nova_common import load_inputs as original_inputs


def structural_views(names,parents):
    buckets={}
    for parent,indices in parents.items():
        for i in indices:
            pieces=names[i].split('||')
            if len(pieces)!=5:raise ValueError('Unexpected stable coverage identity')
            buckets.setdefault((parent,tuple(pieces[:3])),[]).append(int(i))
    keys=sorted(buckets)
    views={f'view_{i:04d}':buckets[k] for i,k in enumerate(keys)}
    metadata={f'view_{i:04d}':dict(parent_cluster=k[0],covergroup=k[1][0],kind=k[1][1],point=k[1][2]) for i,k in enumerate(keys)}
    return views,metadata


class CorrectedSelector(NovaSelector):
    def __init__(self,*args,stagnation_limit=20,**kwargs):
        super().__init__(*args,**kwargs)
        self.stagnation_limit=stagnation_limit
        self.no_gain={g:0 for g in self.clusters};self.rotated=set();self.rotation_epoch=0

    def target_cluster(self):
        candidates=[]
        for cluster,idx in self.clusters.items():
            hits=int(self.union[idx].sum())
            if hits<len(idx):candidates.append((cluster,len(idx)-hits,hits/len(idx)))
        if not candidates:return None
        available=[c for c in candidates if c[0] not in self.rotated]
        if not available:
            self.rotated.clear();self.rotation_epoch+=1;available=candidates
        maximum=max(c[1] for c in available)
        fraction=min(c[2] for c in available if c[1]==maximum)
        return self.rng.choice(sorted(c[0] for c in available if c[1]==maximum and c[2]==fraction))

    def novelty_scores(self,cluster,ensemble):
        # Missing all sampled hits is not positive evidence of reachability.
        x=np.asarray(self.vectors,dtype=bool)[:,self.clusters[cluster]]
        positive=x.any(axis=1);distances=np.zeros(len(x));candidates=np.flatnonzero(positive)
        for subset in ensemble:
            for start in range(0,len(candidates),256):
                ids=candidates[start:start+256]
                squared=np.count_nonzero(x[ids,None,:] != x[subset][None,:,:],axis=2)
                distances[ids]+=np.sqrt(squared.min(axis=1))
        scores={}
        for arm,rows in self.by_arm.items():
            ids=[i for i in rows if positive[i]]
            if not ids:scores[arm]=None;continue
            values=distances[ids];n=max(1,math.ceil(len(ids)*self.parameters.top_fraction))
            scores[arm]=float(np.sort(values)[-n:].mean())
        return scores

    def choose(self):
        empty=[a for a in self.arms if not self.by_arm[a]]
        if empty and all(self.active[a]>0 for a in empty):
            # A poll that cannot submit must leave RNG and rotation state intact.
            return None,dict(rule='await_cold_start_feedback',scores=None,target=None)
        target=self.target_cluster()
        if target is None:return None,dict(rule='coverage_closed',target=None,scores=None)
        common=dict(target=target,rotation_epoch=self.rotation_epoch,rotated_count=len(self.rotated))
        if empty:
            available=[a for a in empty if self.active[a]==0]
            if not available:return None,dict(rule='await_cold_start_feedback',scores=None,**common)
            arm=self.rng.choice(available)
            return arm,dict(rule='cold_start_empty_history',scores=None,empty_history_arms=empty,**common)
        ensemble,fallbacks=self.sample_ensemble(target);scores=self.novelty_scores(target,ensemble)
        eligible=[a for a in self.arms if scores[a] is not None]
        if not eligible:
            least=min(len(self.by_arm[a])+self.active[a] for a in self.arms)
            choices=[a for a in self.arms if len(self.by_arm[a])+self.active[a]==least]
            rule='unobserved_view_balanced_exploration'
        else:
            best=max(scores[a] for a in eligible);choices=[a for a in eligible if scores[a]==best]
            least=min(self.active[a] for a in choices);choices=[a for a in choices if self.active[a]==least]
            rule='nova_positive_evidence_ensemble_nn'
        arm=self.rng.choice(choices)
        return arm,dict(rule=rule,scores=scores,eligible_test_ids=eligible,empty_ensemble_fallbacks=fallbacks,
            ensemble_history_indices=ensemble,**common)

    def feedback(self,arm,vector=None,target=None):
        before=self.union.copy();super().feedback(arm,vector)
        if vector is not None and target is not None:
            idx=self.clusters[target]
            if np.any(self.union[idx]&~before[idx]):
                self.no_gain[target]=0;self.rotated.discard(target)
            else:
                self.no_gain[target]+=1
                if self.no_gain[target]>=self.stagnation_limit:
                    self.rotated.add(target);self.no_gain[target]=0


def load_inputs():
    inputs=original_inputs();parents=inputs['clusters'];views,metadata=structural_views(inputs['names'],parents)
    inputs.update(parent_clusters=parents,clusters=views,view_metadata=metadata)
    inputs['selector']=CorrectedSelector(inputs['entries'],views,inputs['history'],inputs['config']['seed'],
        Parameters(**inputs['config']['policy']),stagnation_limit=20)
    return inputs
