#include "component_profile.h"
#include <cstdlib>
#include <list>
#include <vector>
namespace ORB_SLAM3 {class KeyFrame;}
#if ORB_PROFILE_HAVE_COMPACT
#include "CompactInvertedFile.h"
#endif
namespace cp=component_profile;
using Pointer=ORB_SLAM3::KeyFrame*;
struct Reference:std::vector<std::list<Pointer>> {
    size_t liveEntries()const{size_t n=0;for(const auto& l:*this)n+=l.size();return n;}
    size_t retainedSlots()const{return liveEntries();}
    size_t storageBytes()const{return capacity()*sizeof(std::list<Pointer>)+liveEntries()*24;}
};
template<class T>int observe(size_t w,size_t p){
    ORB_COMPONENT_CHECKPOINT("initial");T t;
    auto state=[&](){return cp::count("capacity_bytes",t.storageBytes())+cp::count("live",t.liveEntries())+cp::count("retained_slots",t.retainedSlots())+cp::count("words",t.size());};
    auto append=[&](size_t i){t[(i*239ULL)%w].push_back(reinterpret_cast<Pointer>((i+1)*16));};
    cp::phase("heads",w,[&]{t.resize(w);});ORB_COMPONENT_CHECKPOINT("heads",state());
    cp::phase("first_insert",p?1:0,[&]{if(p)append(0);});ORB_COMPONENT_CHECKPOINT("first_insert",state());
    cp::phase("insert",p?p-1:0,[&]{for(size_t i=1;i<p;++i)append(i);});ORB_COMPONENT_CHECKPOINT("filled",state());
    uint64_t h=1469598103934665603ULL;
    cp::phase("scan",16*(w+p),[&]{for(int r=0;r<16;++r)for(size_t word=0;word<w;++word){auto&& l=t[word];for(auto value:l)h=cp::mix(cp::mix(h,word),reinterpret_cast<uintptr_t>(value));}});
    size_t erased=0;
    cp::phase("partial_erase",p,[&]{for(size_t word=0;word<w;++word){auto&& l=t[word];for(auto it=l.begin();it!=l.end();){size_t i=reinterpret_cast<uintptr_t>(*it)/16-1;if(i%10){it=l.erase(it);++erased;}else ++it;}}});
    ORB_COMPONENT_CHECKPOINT("partial",state());
    cp::phase("refill",erased,[&]{for(size_t i=0;i<p;++i)if(i%10)append(i);});ORB_COMPONENT_CHECKPOINT("refilled",state());
    uint64_t refill=1469598103934665603ULL;
    for(size_t word=0;word<w;++word){auto&& l=t[word];for(auto value:l)refill=cp::mix(cp::mix(refill,word),reinterpret_cast<uintptr_t>(value));}
    cp::phase("erase_all",p,[&]{for(size_t word=0;word<w;++word){auto&& l=t[word];for(auto it=l.begin();it!=l.end();)it=l.erase(it);}});ORB_COMPONENT_CHECKPOINT("empty",state());
    cp::phase("clear",w,[&]{t.clear();});ORB_COMPONENT_CHECKPOINT("cleared",state());
    std::cout<<"{\"type\":\"result\",\"scan_hash\":\""<<h<<"\",\"refill_hash\":\""<<refill<<"\",\"erased\":"<<erased<<",\"postings\":"<<p<<",\"words\":"<<w<<"}"<<std::endl;return 0;
}
int main(int argc,char**argv){try{
    if(argc!=4)return 2;size_t w=std::strtoull(argv[2],nullptr,10),p=std::strtoull(argv[3],nullptr,10);
    if(!w||w>=UINT32_MAX||p>=UINT32_MAX)return 2;
    if(std::string(argv[1])=="reference")return observe<Reference>(w,p);
#if ORB_PROFILE_HAVE_COMPACT
    if(std::string(argv[1])=="compact")return observe<ORB_SLAM3::CompactInvertedFile>(w,p);
#endif
    return 2;
}catch(const std::exception& e){std::cerr<<e.what()<<std::endl;return 3;}}
