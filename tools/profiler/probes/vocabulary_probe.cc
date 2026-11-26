#include "Thirdparty/DBoW2/DBoW2/FORB.h"
#include "Thirdparty/DBoW2/DBoW2/TemplatedVocabulary.h"
#if ORB_PROFILE_HAVE_COMPACT
#include "CompactORBVocabulary.h"
#endif
#include "component_profile.h"
#include <cstring>
#include <memory>
#include <random>
using Old=DBoW2::TemplatedVocabulary<DBoW2::FORB::TDescriptor,DBoW2::FORB>;
namespace cp=component_profile;
struct Inspect:Old {
    size_t nodeCount()const{return m_nodes.size();}
    size_t storageBytes()const{
        size_t n=m_nodes.capacity()*sizeof(Node)+m_words.capacity()*sizeof(Node*);
        for(const auto& x:m_nodes)n+=x.children.capacity()*sizeof(unsigned int)+
            x.descriptor.total()*x.descriptor.elemSize()+(x.descriptor.u?sizeof(cv::UMatData):0);
        return n;
    }
};
uint64_t hashBow(uint64_t h,const DBoW2::BowVector& b){
    for(const auto& p:b){uint64_t bits;std::memcpy(&bits,&p.second,8);h=cp::mix(cp::mix(h,p.first),bits);}return h;
}
template<class V>int observe(const char* path){
    ORB_COMPONENT_CHECKPOINT("initial");std::unique_ptr<V> v(new V);
    cp::phase("load",1,[&]{if(!v->loadFromTextFile(path))throw std::runtime_error("Load failed");});
    auto state=[&](){return cp::count("capacity_bytes",v->storageBytes())+cp::count("nodes",v->nodeCount())+cp::count("words",v->size());};
    ORB_COMPONENT_CHECKPOINT("loaded",state());
    std::mt19937 rng(20261117);std::vector<cv::Mat> descriptors;
    for(size_t i=0;i<2048;++i){cv::Mat d(1,32,CV_8U);for(int j=0;j<32;++j)d.at<unsigned char>(0,j)=rng()%256;descriptors.push_back(d);}
    for(size_t i=0;i<512;++i)descriptors.push_back(v->getWord((i*239ULL)%v->size()).clone());
    uint64_t scalar=1469598103934665603ULL,bow=scalar,direct=scalar,words=scalar;
    cp::phase("quantize",descriptors.size()*8,[&]{for(int r=0;r<8;++r)for(const auto& d:descriptors)scalar=cp::mix(scalar,v->transform(d));});
    cp::phase("bow",8192,[&]{for(size_t b=0;b<64;++b){std::vector<cv::Mat> batch;for(size_t j=0;j<128;++j)batch.push_back(descriptors[(b*128+j)%descriptors.size()]);DBoW2::BowVector out;v->transform(batch,out);bow=hashBow(bow,out);}});
    cp::phase("direct_index",8192,[&]{for(size_t b=0;b<64;++b){std::vector<cv::Mat> batch;for(size_t j=0;j<128;++j)batch.push_back(descriptors[(b*128+j)%descriptors.size()]);DBoW2::BowVector out;DBoW2::FeatureVector f;v->transform(batch,out,f,4);direct=hashBow(direct,out);for(const auto& p:f){direct=cp::mix(direct,p.first);for(auto id:p.second)direct=cp::mix(direct,id);}}});
    cp::phase("get_word",100000,[&]{for(size_t i=0;i<100000;++i){auto d=v->getWord((i*239ULL)%v->size());words=cp::mix(words,d.template at<unsigned char>(0,i%32));}});
    uint64_t scores=1469598103934665603ULL;
    cp::phase("score",4096,[&]{
        for(int i=0;i<4096;++i) {
            DBoW2::BowVector a,b;a.addWeight(i%32,0.5);a.addWeight((i+3)%32,0.5);
            b.addWeight(i%32,0.5);b.addWeight((i+5)%32,0.5);
            const double vscore=v->score(a,b);uint64_t bits;std::memcpy(&bits,&vscore,8);scores=cp::mix(scores,bits);
        }
    });
    ORB_COMPONENT_CHECKPOINT("before_reload",state());
    cp::phase("reload",1,[&]{if(!v->loadFromTextFile(path))throw std::runtime_error("Reload failed");});
    ORB_COMPONENT_CHECKPOINT("reloaded",state());
    const size_t nodes=v->nodeCount(),nwords=v->size();
    cp::phase("destroy",1,[&]{v.reset();});ORB_COMPONENT_CHECKPOINT("destroyed",cp::count("capacity_bytes",0));
    std::cout<<"{\"type\":\"result\",\"scalar_hash\":\""<<scalar<<"\",\"bow_hash\":\""<<bow<<"\",\"direct_hash\":\""<<direct
             <<"\",\"word_hash\":\""<<words<<"\",\"score_hash\":\""<<scores<<"\",\"nodes\":"<<nodes<<",\"words\":"<<nwords<<"}"<<std::endl;
    return 0;
}
int main(int argc,char**argv){try{
    if(argc!=3)return 2;
    if(std::string(argv[1])=="reference")return observe<Inspect>(argv[2]);
#if ORB_PROFILE_HAVE_COMPACT
    if(std::string(argv[1])=="compact")return observe<ORB_SLAM3::CompactORBVocabulary>(argv[2]);
#endif
    return 2;
}catch(const std::exception& e){std::cerr<<e.what()<<std::endl;return 3;}}
